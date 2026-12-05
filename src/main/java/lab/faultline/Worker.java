package lab.faultline;

import java.sql.*;
import java.util.UUID;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicBoolean;

final class Worker {
  private final Database db;
  private final int leaseMs, backoffMs;
  private final String owner = UUID.randomUUID().toString();

  Worker(Database db, int leaseMs, int backoffMs) {
    this.db = db;
    this.leaseMs = leaseMs;
    this.backoffMs = backoffMs;
  }

  record Work(UUID id, long token, int attempt, String fault, int workMs) {}

  private Work claim() throws Exception {
    return db.tx(
        c -> {
          try (var p =
                  Database.query(
                      c,
                      "select id,lease_version,cycle_attempt,case when repaired then 'none' else"
                          + " request->>'fault' end, (request->>'work_ms')::int from fl_claim(?,?)",
                      owner,
                      leaseMs);
              var rows = p.executeQuery()) {
            if (!rows.next()) return null;
            return new Work(
                rows.getObject(1, UUID.class),
                rows.getLong(2),
                rows.getInt(3),
                rows.getString(4),
                rows.getInt(5));
          }
        });
  }

  private void mark(Work w, String event, String detail) throws Exception {
    db.scalar("select fl_event(?,?,?,?)", w.id, w.token, event, detail);
  }

  private static void crash() throws Exception {
    // Only this disposable worker process is targeted. The supervisor remains available.
    if (System.getProperty("os.name").toLowerCase().contains("linux")) {
      new ProcessBuilder(
              "/bin/sh",
              "-c",
              "kill -KILL \"$1\"",
              "faultline-self",
              Long.toString(ProcessHandle.current().pid()))
          .start()
          .waitFor();
    }
    Runtime.getRuntime().halt(74);
  }

  private void dispatchOne() throws Exception {
    db.tx(
        c -> {
          var id =
              Database.scalar(
                  c,
                  "select o.job_id from outbox o where not exists(select 1 from effects e where"
                      + " e.job_id=o.job_id) order by o.created_at for update of o skip locked"
                      + " limit 1");
          if (id != null) Database.scalar(c, "select fl_deliver(?::uuid)", id);
          return null;
        });
  }

  boolean step() throws Exception {
    db.scalar("select fl_reap(?)", backoffMs);
    dispatchOne();
    Work w = claim();
    if (w == null) return false;
    if (!db.flag("select fl_start(?,?,?)", w.id, owner, w.token)) return true;
    var span = Telemetry.start("queue.attempt");
    span.setAttribute("job.id", w.id.toString());
    try {
      return perform(w);
    } catch (Exception e) {
      span.setStatus(io.opentelemetry.api.trace.StatusCode.ERROR);
      throw e;
    } finally {
      span.end();
    }
  }

  private boolean perform(Work w) throws Exception {
    boolean first = w.attempt == 1;
    if (w.fault.equals("poison_job")) {
      db.flag(
          "select fl_fail(?,?,?,?,?)", w.id, owner, w.token, "Poison payload rejected", backoffMs);
      return true;
    }
    if (first && w.fault.equals("timeout")) {
      mark(w, "TIMEOUT", "Worker stopped renewing its lease");
      return true;
    }
    boolean before = first && w.fault.equals("crash_before_commit");
    boolean disconnect = first && w.fault.equals("db_disconnect");
    if (before || disconnect)
      mark(
          w,
          before ? "CRASH_WINDOW" : "DB_DISCONNECT",
          "Intent transaction will end before commit");
    var lost = new AtomicBoolean();
    try (var heart = Executors.newSingleThreadScheduledExecutor()) {
      var interval = Math.max(15, leaseMs / 3);
      var pulse =
          heart.scheduleAtFixedRate(
              () -> {
                try {
                  if (!db.flag("select fl_heartbeat(?,?,?,?)", w.id, owner, w.token, leaseMs))
                    lost.set(true);
                } catch (Exception e) {
                  lost.set(true);
                }
              },
              interval,
              interval,
              TimeUnit.MILLISECONDS);
      try {
        if (w.workMs > 0) Thread.sleep(w.workMs);
        if (lost.get()) return true;
        boolean published =
            db.tx(
                c -> {
                  if (!Database.yes(
                      Database.scalar(c, "select fl_publish(?,?,?)", w.id, owner, w.token)))
                    return false;
                  if (before) crash();
                  if (disconnect) {
                    c.abort(Runnable::run);
                    throw new SQLException("Injected connection loss", "08006");
                  }
                  return true;
                });
        if (!published) return true;
        if (first && w.fault.equals("crash_after_commit_before_ack")) {
          mark(w, "CRASH_WINDOW", "Intent committed; worker exits before acknowledgment");
          crash();
        }
        if (first && w.fault.equals("duplicate_delivery")) {
          db.flag("select fl_deliver(?)", w.id);
          db.flag("select fl_deliver(?)", w.id);
        }
        db.flag("select fl_ack(?,?,?)", w.id, owner, w.token);
      } finally {
        pulse.cancel(false);
      }
    }
    return true;
  }

  void loop() throws InterruptedException {
    while (!Thread.currentThread().isInterrupted()) {
      try {
        if (!step()) Thread.sleep(90);
      } catch (SQLException e) {
        System.err.println("worker_database_retry sqlstate=" + e.getSQLState());
        Thread.sleep(150);
      } catch (InterruptedException e) {
        throw e;
      } catch (Exception e) {
        System.err.println("worker_retry type=" + e.getClass().getSimpleName());
        Thread.sleep(180);
      }
    }
  }
}
