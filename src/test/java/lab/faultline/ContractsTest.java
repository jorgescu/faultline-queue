package lab.faultline;

import static org.junit.jupiter.api.Assertions.*;

import java.util.UUID;
import org.junit.jupiter.api.Test;

class ContractsTest {
  @Test
  void boundedIntegers() throws Exception {
    var n = Api.PARSER.readTree("{\"work_ms\":2.5}");
    assertThrows(Problem.class, () -> Api.integer(n, "work_ms", 0, 0, 5000));
    assertEquals(3, Api.integer(n, "max_attempts", 3, 1, 6));
  }

  @Test
  void strictIds() {
    assertThrows(Problem.class, () -> Api.uuid("1-1-1-1-1"));
    var id = UUID.randomUUID();
    assertEquals(id, Api.uuid(id.toString()));
    assertThrows(Problem.class, () -> Api.checked("label with space", 48, "client"));
  }

  @Test
  void jsonIsUnambiguous() {
    assertThrows(Exception.class, () -> Api.PARSER.readTree("{\"x\":1,\"x\":2}"));
    assertThrows(Exception.class, () -> Api.PARSER.readTree("{} {}"));
  }
}
