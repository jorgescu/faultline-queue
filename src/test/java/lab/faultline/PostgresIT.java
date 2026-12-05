package lab.faultline;

import static org.junit.jupiter.api.Assertions.assertEquals;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.testcontainers.containers.PostgreSQLContainer;

@EnabledIfEnvironmentVariable(named = "FAULTLINE_TESTCONTAINERS", matches = "1")
class PostgresIT {
  @Test
  void transactionalFailureMatrix() throws Exception {
    try (var pg = new PostgreSQLContainer<>("postgres:16.14-bookworm@sha256:64154d0babcb1741988719e703419af0382b19953706149f9872fbd0f438efa8")) {
      pg.start();
      var pb =
          new ProcessBuilder(
                  "python3",
                  "tests/integration.py",
                  "--existing",
                  "--out",
                  "target/container-evidence")
              .inheritIO();
      pb.environment().put("PGHOST", pg.getHost());
      pb.environment().put("PGPORT", "" + pg.getMappedPort(5432));
      pb.environment().put("PGUSER", pg.getUsername());
      pb.environment().put("PGPASSWORD", pg.getPassword());
      pb.environment().put("PGDATABASE", pg.getDatabaseName());
      assertEquals(0, pb.start().waitFor());
    }
  }
}
