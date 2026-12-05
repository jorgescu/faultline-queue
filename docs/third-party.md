# Third-party components

Runtime libraries in the private Java distribution are identified by their Maven coordinates. Each row links to the accompanying notices extracted from its published JAR. The new project source has no selected outbound license. Test dependencies and database binaries are installed separately.

| Component | SHA-256 of upstream JAR | Notices |
|---|---|---|
| io.opentelemetry:opentelemetry-sdk:1.49.0 | `d6fdaf0f04724d5c9362db2f809fd21f36e95c9c039d22fe695692d606107bff` | [Notices](third-party/opentelemetry-sdk.txt) |
| io.opentelemetry:opentelemetry-api:1.49.0 | `a813c9a92b82a4ffa3a62e88216a9e9ef9a407fcd41614fe596b2895167ed638` | [Notices](third-party/opentelemetry-api.txt) |
| io.opentelemetry:opentelemetry-context:1.49.0 | `17de3c85b341240b3b216c43adbd244c9fbd39c9e5448306d56460f80599a76b` | [Notices](third-party/opentelemetry-context.txt) |
| io.opentelemetry:opentelemetry-sdk-common:1.49.0 | `b06214ccf3cda749edcd426c1492483e201e1fcfadb9f9cba8ecb439ff5c5d0f` | [Notices](third-party/opentelemetry-sdk-common.txt) |
| io.opentelemetry:opentelemetry-sdk-trace:1.49.0 | `483bf21dde1df1a2c9875ba7dff1e3c8c1a63789cd45ad58223ec64b5951318e` | [Notices](third-party/opentelemetry-sdk-trace.txt) |
| io.opentelemetry:opentelemetry-sdk-metrics:1.49.0 | `cf28ea29fcfd4577a4a3bda388ac08cbbb86e4b1b534822848ea5c5554bfd603` | [Notices](third-party/opentelemetry-sdk-metrics.txt) |
| io.opentelemetry:opentelemetry-sdk-logs:1.49.0 | `edf7f2411d5180099efebc5a5e2f01378f647897671aa9819f2064e24b6f7e9f` | [Notices](third-party/opentelemetry-sdk-logs.txt) |
| org.postgresql:postgresql:42.7.15 | `9776fca62dfc84f312d5c1aff9791f6f3cf56d518a8eca4a3a8dca7a95ef8881` | [Notices](third-party/postgresql.txt) |
| org.checkerframework:checker-qual:3.55.1 | `857658c8bdcbff794949a8d9922f88d63ee3751c203c7cd7d21ea97f9e745288` | [Notices](third-party/checker-qual.txt) |
| com.fasterxml.jackson.core:jackson-databind:2.20.1 | `34bbeb4526fff4f8565b12106bf85a6afcbae858966d489b54214ac46b2e26e8` | [Notices](third-party/jackson-databind.txt) |
| com.fasterxml.jackson.core:jackson-annotations:2.20 | `959a2ffb2d591436f51f183c6a521fc89347912f711bf0cae008cdf045d95319` | [Notices](third-party/jackson-annotations.txt) |
| com.fasterxml.jackson.core:jackson-core:2.20.1 | `ffab4d957daa2796cf24cb66d0b78a7090f1bcbe17c3a4578f09affaaf137089` | [Notices](third-party/jackson-core.txt) |

The OpenTelemetry SDK modules declare Apache License 2.0 in their Maven POMs. The [full license text](third-party/Apache-2.0.txt) accompanies those declarations.
