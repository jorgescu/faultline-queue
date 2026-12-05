package lab.faultline;

import com.sun.net.httpserver.*;
import java.net.*;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.*;

public final class Main {
  static String env(String k, String fallback) {
    return System.getenv().getOrDefault(k, fallback);
  }

  static int number(String k, int d, int lo, int hi) {
    int n = Integer.parseInt(env(k, "" + d));
    if (n < lo || n > hi) throw new IllegalArgumentException(k + " outside permitted range");
    return n;
  }

  static Database database() {
    return new Database(
        env("JDBC_URL", "jdbc:postgresql://127.0.0.1:5432/faultline"),
        env("PGUSER", "faultline"),
        Objects.requireNonNull(System.getenv("PGPASSWORD"), "Set PGPASSWORD"));
  }

  public static void main(String[] args) throws Exception {
    String mode = args.length == 0 ? "all" : args[0];
    if (mode.equals("healthcheck")) {
      try (var client = java.net.http.HttpClient.newHttpClient()) {
        var url = URI.create("http://127.0.0.1:" + number("PORT", 8080, 1, 65535) + "/healthz");
        var req =
            java.net.http.HttpRequest.newBuilder(url)
                .timeout(java.time.Duration.ofSeconds(3))
                .build();
        if (client.send(req, java.net.http.HttpResponse.BodyHandlers.discarding()).statusCode()
            != 200) throw new IllegalStateException("Lab is not ready");
      }
      return;
    }
    Database db = database();
    db.migrate();
    var worker =
        new Worker(db, number("LEASE_MS", 1600, 120, 60000), number("BACKOFF_MS", 180, 20, 4000));
    if (mode.equals("migrate")) return;
    if (mode.equals("once")) {
      worker.step();
      return;
    }
    if (mode.equals("worker")) {
      worker.loop();
      return;
    }
    if (!Set.of("api", "all").contains(mode))
      throw new IllegalArgumentException("Expected all, api, migrate, worker or once");
    String admin = Objects.requireNonNull(System.getenv("ADMIN_TOKEN"), "Set ADMIN_TOKEN");
    if (admin.length() < 20)
      throw new IllegalArgumentException("Use an admin token of at least 20 characters");
    var server =
        HttpServer.create(
            new InetSocketAddress(env("HTTP_BIND", "127.0.0.1"), number("PORT", 8080, 1, 65535)),
            48);
    var executor = Executors.newVirtualThreadPerTaskExecutor();
    server.setExecutor(executor);
    server.createContext("/", new Api(db, admin));
    server.start();
    System.out.println("faultline_ready port=" + server.getAddress().getPort());
    var children = ConcurrentHashMap.<Process>newKeySet();
    var stopping = new AtomicBoolean();
    Runtime.getRuntime()
        .addShutdownHook(
            new Thread(
                () -> {
                  stopping.set(true);
                  server.stop(0);
                  children.forEach(Process::destroy);
                  executor.shutdownNow();
                }));
    if (mode.equals("all")) {
      int count = number("WORKERS", 2, 1, 8);
      for (int i = 0; i < count; i++)
        Thread.ofPlatform()
            .name("supervisor-" + i)
            .start(
                () -> {
                  while (!stopping.get()) {
                    try {
                      var child =
                          new ProcessBuilder(
                                  Path.of(System.getProperty("java.home"), "bin", "java")
                                      .toString(),
                                  "-cp",
                                  System.getProperty("java.class.path"),
                                  Main.class.getName(),
                                  "worker")
                              .inheritIO()
                              .start();
                      children.add(child);
                      if (stopping.get()) child.destroy();
                      int status = child.waitFor();
                      children.remove(child);
                      if (!stopping.get()) {
                        System.out.println("worker_restarted exit=" + status);
                        Thread.sleep(150);
                      }
                    } catch (Exception e) {
                      if (stopping.get()) return;
                      try {
                        Thread.sleep(300);
                      } catch (InterruptedException ex) {
                        return;
                      }
                    }
                  }
                });
    }
  }
}
