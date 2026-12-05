package lab.faultline;

import io.opentelemetry.api.common.AttributeKey;
import io.opentelemetry.api.trace.*;
import io.opentelemetry.sdk.common.CompletableResultCode;
import io.opentelemetry.sdk.trace.SdkTracerProvider;
import io.opentelemetry.sdk.trace.data.SpanData;
import io.opentelemetry.sdk.trace.export.*;
import java.util.*;

final class Telemetry {
  // Opt-in local export. Never send payloads, database URLs, keys or client labels.
  private static final Tracer tracer = tracer();

  private static Tracer tracer() {
    var b = SdkTracerProvider.builder();
    if ("1".equals(System.getenv("FAULTLINE_TRACE")))
      b.addSpanProcessor(
          SimpleSpanProcessor.create(
              new SpanExporter() {
                public CompletableResultCode export(Collection<SpanData> spans) {
                  for (var s : spans) {
                    var job = s.getAttributes().get(AttributeKey.stringKey("job.id"));
                    System.out.printf(
                        "{\"operation\":\"%s\",\"trace_id\":\"%s\",\"span_id\":\"%s\",\"status\":\"%s\",\"duration_us\":%d,\"job_id\":%s}%n",
                        s.getName(),
                        s.getTraceId(),
                        s.getSpanId(),
                        s.getStatus().getStatusCode(),
                        (s.getEndEpochNanos() - s.getStartEpochNanos()) / 1000,
                        job == null ? "null" : "\"" + job + "\"");
                  }
                  return CompletableResultCode.ofSuccess();
                }

                public CompletableResultCode flush() {
                  return CompletableResultCode.ofSuccess();
                }

                public CompletableResultCode shutdown() {
                  return CompletableResultCode.ofSuccess();
                }
              }));
    return b.build().get("faultline");
  }

  static Span start(String name) {
    return tracer.spanBuilder(name).startSpan();
  }
}
