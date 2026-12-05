package lab.faultline;

import com.fasterxml.jackson.core.*;
import com.fasterxml.jackson.databind.*;
import com.sun.net.httpserver.*;
import io.opentelemetry.api.trace.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.*;
import java.util.concurrent.Semaphore;

final class Api implements HttpHandler {
  static final Set<String> FAULTS =
      Set.of(
          "none",
          "crash_before_commit",
          "crash_after_commit_before_ack",
          "timeout",
          "duplicate_delivery",
          "db_disconnect",
          "poison_job");
  static final ObjectMapper PARSER =
      new ObjectMapper()
          .enable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS)
          .enable(JsonParser.Feature.STRICT_DUPLICATE_DETECTION);
  static final Set<String> FIELDS = Set.of("message", "fault", "max_attempts", "work_ms");
  final Database db;
  final String admin;
  final Semaphore slots = new Semaphore(48);

  Api(Database db, String admin) {
    this.db = db;
    this.admin = admin;
  }

  record Reply(int status, String type, byte[] bytes) {}

  static Reply json(int status, Object value) throws IOException {
    return new Reply(status, "application/json", Database.JSON.writeValueAsBytes(value));
  }

  static String header(HttpExchange x, String key) {
    return x.getRequestHeaders().getFirst(key);
  }

  static String checked(String s, int max, String label) {
    if (s == null || s.length() > max || !s.matches("[a-zA-Z0-9._:-]+"))
      throw new Problem(400, "Invalid " + label + ".");
    return s;
  }

  static int integer(JsonNode n, String key, int fallback, int lo, int hi) {
    if (!n.has(key)) return fallback;
    var v = n.get(key);
    if (!v.isIntegralNumber() || !v.canConvertToInt() || v.intValue() < lo || v.intValue() > hi)
      throw new Problem(422, "Invalid " + key + ".");
    return v.intValue();
  }

  static Map<String, Object> request(HttpExchange x) throws IOException {
    if (!"application/json"
        .equalsIgnoreCase(
            Optional.ofNullable(header(x, "Content-Type")).orElse("").split(";")[0].trim()))
      throw new Problem(415, "Use application/json.");
    byte[] bytes = x.getRequestBody().readNBytes(8193);
    if (bytes.length > 8192) throw new Problem(413, "Request too large.");
    JsonNode n;
    try {
      n = PARSER.readTree(bytes);
    } catch (JsonProcessingException invalid) {
      throw new Problem(400, "Invalid JSON.");
    }
    if (n == null || !n.isObject()) throw new Problem(422, "Expected an object.");
    n.fieldNames()
        .forEachRemaining(
            k -> {
              if (!FIELDS.contains(k)) throw new Problem(422, "Unknown request field.");
            });
    var msg = n.path("message");
    if (!msg.isTextual()
        || msg.asText().isBlank()
        || msg.asText().codePointCount(0, msg.asText().length()) > 160
        || msg.asText().codePoints().anyMatch(c -> c == 0 || (c >= 0xD800 && c <= 0xDFFF)))
      throw new Problem(422, "Message must be 1–160 characters.");
    if (n.has("fault") && !n.get("fault").isTextual()) throw new Problem(422, "Invalid fault.");
    String fault = n.path("fault").asText("none");
    if (!FAULTS.contains(fault)) throw new Problem(422, "Unknown fault.");
    return Map.of(
        "message",
        msg.asText(),
        "fault",
        fault,
        "max_attempts",
        integer(n, "max_attempts", 3, 1, 6),
        "work_ms",
        integer(n, "work_ms", 0, 0, 5000));
  }

  static UUID uuid(String s) {
    try {
      UUID v = UUID.fromString(s);
      if (v.toString().equalsIgnoreCase(s)) return v;
    } catch (IllegalArgumentException ignored) {
    }
    throw new Problem(400, "Invalid UUID.");
  }

  public void handle(HttpExchange x) throws IOException {
    var span = Telemetry.start("http.request");
    Reply reply;
    boolean acquired = slots.tryAcquire();
    try {
      if (!acquired) throw new Problem(503, "Busy; retry later.");
      reply = route(x, span);
    } catch (Problem e) {
      reply = json(e.status, Map.of("error", e.getMessage()));
    } catch (Exception e) {
      System.err.println("api_error type=" + e.getClass().getSimpleName());
      reply = json(503, Map.of("error", "Database or service unavailable."));
    } finally {
      if (acquired) slots.release();
    }
    span.setAttribute("http.response.status_code", reply.status);
    if (reply.status >= 500) span.setStatus(StatusCode.ERROR);
    try {
      var h = x.getResponseHeaders();
      h.set("Content-Type", reply.type);
      h.set("Cache-Control", "no-store");
      h.set("X-Content-Type-Options", "nosniff");
      h.set(
          "Content-Security-Policy",
          "default-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none';"
              + " base-uri 'none'; object-src 'none'");
      h.set("X-Trace-Id", span.getSpanContext().getTraceId());
      x.sendResponseHeaders(reply.status, reply.bytes.length);
      try (var out = x.getResponseBody()) {
        out.write(reply.bytes);
      }
    } finally {
      span.end();
      x.close();
    }
  }

  private Reply route(HttpExchange x, Span span) throws Exception {
    String path = x.getRequestURI().getPath(), method = x.getRequestMethod();
    String host = Optional.ofNullable(header(x, "Host")).orElse("");
    if (!host.matches("(?i)(localhost|127\\.0\\.0\\.1|\\[::1\\])(:[0-9]{1,5})?"))
      throw new Problem(403, "Local host required.");
    String origin = header(x, "Origin");
    if (origin != null && !origin.equals("http://" + host) && !origin.equals("https://" + host))
      throw new Problem(403, "Cross-origin request rejected.");
    if (method.equals("GET")) {
      var assets =
          Map.of(
              "/",
              "index.html",
              "/app.css",
              "app.css",
              "/app.js",
              "app.js",
              "/openapi.json",
              "openapi.json");
      if (assets.containsKey(path)) {
        var file = assets.get(path);
        var type =
            file.endsWith("html")
                ? "text/html; charset=utf-8"
                : file.endsWith("css")
                    ? "text/css"
                    : file.endsWith("js") ? "text/javascript" : "application/json";
        return new Reply(200, type, Database.resource("/web/" + file));
      }
      if (path.equals("/healthz")) {
        db.scalar("select 1");
        return json(200, Map.of("status", "ready", "database", "postgresql"));
      }
      if (path.equals("/metrics"))
        return new Reply(
            200, "text/plain; version=0.0.4", db.metrics().getBytes(StandardCharsets.UTF_8));
    }
    if (!path.equals("/v1/jobs") && !path.startsWith("/v1/jobs/"))
      throw new Problem(404, "Route not found.");
    String client = checked(header(x, "X-Client-Id"), 48, "client label");
    if (path.equals("/v1/jobs")) {
      if (method.equals("GET")) return json(200, db.list(client));
      if (!method.equals("POST")) throw new Problem(405, "Method not allowed.");
      String key = checked(header(x, "Idempotency-Key"), 96, "idempotency key");
      var body = request(x);
      String correlation = header(x, "X-Correlation-Id");
      var sub =
          db.enqueue(
              client,
              key,
              Database.JSON.writeValueAsString(body),
              correlation == null ? UUID.randomUUID() : uuid(correlation),
              (int) body.get("max_attempts"));
      span.setAttribute("job.id", sub.id().toString());
      x.getResponseHeaders().set("Location", "/v1/jobs/" + sub.id());
      return json(sub.created() ? 201 : 200, db.job(client, sub.id()));
    }
    String[] parts = path.substring("/v1/jobs/".length()).split("/", -1);
    UUID id = uuid(parts[0]);
    span.setAttribute("job.id", id.toString());
    if (parts.length == 1 && method.equals("GET")) return json(200, db.job(client, id));
    if (parts.length != 2 || !Set.of("cancel", "requeue").contains(parts[1]))
      throw new Problem(parts.length == 1 ? 405 : 404, "Unsupported route or method.");
    if (!method.equals("POST")) throw new Problem(405, "Method not allowed.");
    boolean requeue = parts[1].equals("requeue");
    if (requeue
        && !MessageDigest.isEqual(
            ("Bearer " + admin).getBytes(StandardCharsets.UTF_8),
            Optional.ofNullable(header(x, "Authorization"))
                .orElse("")
                .getBytes(StandardCharsets.UTF_8)))
      throw new Problem(403, "Operator token required.");
    db.transition(client, id, requeue);
    return json(200, db.job(client, id));
  }
}
