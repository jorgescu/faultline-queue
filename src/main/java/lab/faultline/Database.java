package lab.faultline;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.security.*;
import java.sql.*;
import java.util.*;

final class Database {
  static final ObjectMapper JSON = new ObjectMapper();
  private final String url, user, password;

  Database(String url, String user, String password) {
    this.url = url;
    this.user = user;
    this.password = password;
  }

  Connection open() throws SQLException {
    var props = new Properties();
    props.setProperty("user", user);
    props.setProperty("password", password);
    props.setProperty("connectTimeout", "3");
    props.setProperty("socketTimeout", "8");
    props.setProperty("ApplicationName", "faultline-lab");
    return DriverManager.getConnection(url, props);
  }

  interface Unit<T> {
    T run(Connection c) throws Exception;
  }

  <T> T tx(Unit<T> unit) throws Exception {
    try (var c = open()) {
      c.setAutoCommit(false);
      try {
        var result = unit.run(c);
        c.commit();
        return result;
      } catch (Exception e) {
        try {
          c.rollback();
        } catch (SQLException ignored) {
        }
        throw e;
      }
    }
  }

  static PreparedStatement query(Connection c, String sql, Object... values) throws SQLException {
    var p = c.prepareStatement(sql);
    for (int i = 0; i < values.length; i++) p.setObject(i + 1, values[i]);
    return p;
  }

  static String scalar(Connection c, String sql, Object... args) throws SQLException {
    try (var p = query(c, sql, args);
        var r = p.executeQuery()) {
      return r.next() ? r.getString(1) : null;
    }
  }

  String scalar(String sql, Object... args) throws Exception {
    return tx(c -> scalar(c, sql, args));
  }

  static boolean yes(String s) {
    return "t".equals(s) || "true".equals(s);
  }

  boolean flag(String sql, Object... args) throws Exception {
    return yes(scalar(sql, args));
  }

  static byte[] resource(String path) throws IOException {
    try (var in = Database.class.getResourceAsStream(path)) {
      if (in == null) throw new FileNotFoundException(path);
      return in.readAllBytes();
    }
  }

  void migrate() throws Exception {
    byte[] file = resource("/db/migration/V001__queue.sql");
    String hash = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(file));
    tx(
        c -> {
          scalar(c, "select pg_advisory_xact_lock(1450551301)");
          try (var st = c.createStatement()) {
            st.execute(
                "create table if not exists schema_changes(version int primary key, sha256 text not"
                    + " null)");
            String old = scalar(c, "select sha256 from schema_changes where version=1");
            if (old != null && !old.equals(hash))
              throw new IllegalStateException("Migration checksum mismatch");
            if (old == null) {
              st.execute(new String(file, StandardCharsets.UTF_8));
              try (var p = query(c, "insert into schema_changes values(1,?)", hash)) {
                p.executeUpdate();
              }
            }
          }
          return null;
        });
  }

  record Submission(UUID id, boolean created) {}

  Submission enqueue(String client, String key, String payload, UUID correlation, int limit)
      throws Exception {
    return tx(
        c -> {
          var id = UUID.randomUUID();
          var inserted =
              scalar(
                  c,
                  "insert into jobs(id,client_id,idem_key,request,correlation_id,max_attempts)"
                      + " values(?,?,?,?::jsonb,?,?) on conflict(client_id,idem_key) do nothing"
                      + " returning id",
                  id,
                  client,
                  key,
                  payload,
                  correlation,
                  limit);
          if (inserted != null) {
            scalar(c, "select fl_event(?,0,'QUEUED','Producer submitted a job')", id);
            return new Submission(id, true);
          }
          var found =
              scalar(
                  c,
                  "select id from jobs where client_id=? and idem_key=? and request=?::jsonb",
                  client,
                  key,
                  payload);
          if (found == null) throw new Problem(409, "Key already belongs to a different request.");
          return new Submission(UUID.fromString(found), false);
        });
  }

  static final String VIEW =
      """
      select jsonb_build_object('id',j.id,'state',j.state,'fault',j.request->>'fault','correlation_id',j.correlation_id,
      'message',j.request->>'message','attempt',j.cycle_attempt,'max_attempts',j.max_attempts,'token',j.lease_version,
      'lease_until',j.lease_until,'created_at',j.created_at,'available_at',j.available_at,
      'outbox',(select count(*) from outbox o where o.job_id=j.id),'effects',(select count(*) from effects e where e.job_id=j.id),
      'events',coalesce((select jsonb_agg(to_jsonb(a) order by a.seq) from attempts a where a.job_id=j.id),'[]'::jsonb))
      from jobs j where j.client_id=? and j.id=?
      """;

  JsonNode job(String client, UUID id) throws Exception {
    String data = scalar(VIEW, client, id);
    if (data == null) throw new Problem(404, "Job not found.");
    return JSON.readTree(data);
  }

  JsonNode list(String client) throws Exception {
    return JSON.readTree(
        scalar(
            """
            select coalesce(jsonb_agg(to_jsonb(s) order by s.created_at desc,s.id),'[]'::jsonb) from
            (select j.id,j.state,j.lease_version as token,j.created_at,j.request->>'fault' as fault,j.request->>'message' as message
             from jobs j where client_id=? order by created_at desc,id limit 40) s\
            """,
            client));
  }

  void transition(String client, UUID id, boolean requeue) throws Exception {
    tx(
        c -> {
          var state =
              scalar(c, "select state from jobs where client_id=? and id=? for update", client, id);
          if (state == null) throw new Problem(404, "Job not found.");
          if (!requeue && state.equals("CANCELLED")) return null;
          boolean ok =
              requeue
                  ? state.equals("DEAD_LETTER")
                  : Set.of("QUEUED", "RETRY_WAIT").contains(state)
                      && scalar(c, "select job_id from outbox where job_id=?", id) == null;
          if (!ok) throw new Problem(409, "Transition unavailable from this state.");
          String sql =
              requeue
                  ? "update jobs set"
                        + " state='QUEUED',repaired=true,cycle_attempt=0,available_at=clock_timestamp(),updated_at=clock_timestamp()"
                        + " where id=? returning lease_version"
                  : "update jobs set state='CANCELLED',updated_at=clock_timestamp() where id=?"
                        + " returning lease_version";
          long token = Long.parseLong(scalar(c, sql, id));
          scalar(
              c,
              "select fl_event(?,?,?,?)",
              id,
              token,
              requeue ? "REQUEUED" : "CANCELLED",
              requeue
                  ? "Operator repaired the synthetic fault and issued a new retry budget"
                  : "Producer cancelled before durable intent");
          return null;
        });
  }

  String metrics() throws Exception {
    return tx(
        c -> {
          StringBuilder b = new StringBuilder("# TYPE faultline_jobs gauge\n");
          try (var s = c.createStatement();
              var r =
                  s.executeQuery("select state,count(*) from jobs group by state order by state")) {
            while (r.next())
              b.append("faultline_jobs{state=\"")
                  .append(r.getString(1))
                  .append("\"} ")
                  .append(r.getLong(2))
                  .append('\n');
          }
          for (String table : List.of("attempts", "outbox", "effects")) {
            b.append("# TYPE faultline_")
                .append(table)
                .append("_rows gauge\nfaultline_")
                .append(table)
                .append("_rows ")
                .append(scalar(c, "select count(*) from " + table))
                .append('\n');
          }
          return b.toString();
        });
  }
}
