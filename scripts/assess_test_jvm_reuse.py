"""Measure fork overhead and isolation with the local JDK and JUnit 4, offline."""

import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import time


SOURCE = """
import org.junit.Test;
import org.junit.runner.JUnitCore;
import org.junit.runner.Result;
import static org.junit.Assert.*;

public class ReuseProbe {
    public static class Pure {
        @Test public void check() { assertEquals(42, 40 + 2); }
    }
    public static class State {
        static int calls;
        @Test public void initial() { assertEquals(0, calls++); }
        @Test public void property() {
            assertNull(System.setProperty("jolink.bench.state", "changed"));
        }
    }
    public static void main(String[] args) {
        for (int i = 0; i < Integer.parseInt(args[0]); i++) {
            Result result = JUnitCore.runClasses(args[1].equals("pure") ? Pure.class : State.class);
            System.out.println(result.getFailureCount());
        }
    }
}
"""


def main():
    repo = Path.home() / ".m2/repository"
    jars = [repo / "junit/junit/4.13.2/junit-4.13.2.jar",
            repo / "org/hamcrest/hamcrest-core/1.3/hamcrest-core-1.3.jar"]
    with tempfile.TemporaryDirectory() as temp:
        source = Path(temp) / "ReuseProbe.java"
        source.write_text(SOURCE, encoding="utf-8")
        cp = os.pathsep.join(map(str, [temp, *jars]))
        subprocess.run(["javac", "-proc:none", "-cp", cp, str(source)], check=True)

        def trial(suite, processes, repetitions):
            start = time.perf_counter()
            failures = []
            for _ in range(processes):
                output = subprocess.check_output(
                    ["java", "-cp", cp, "ReuseProbe", str(repetitions), suite], text=True, timeout=30)
                failures.extend(map(int, output.splitlines()))
            return round(1000 * (time.perf_counter() - start)), failures

        for suite in ("pure", "state"):
            for processes, repetitions in ((5, 1), (1, 5)):
                samples = [trial(suite, processes, repetitions) for _ in range(3)]
                assert all(row[1] == samples[0][1] for row in samples)
                print(suite, processes, "JVMs", statistics.median(s[0] for s in samples),
                      "ms per five runs, failures by run", samples[0][1])


if __name__ == "__main__":
    main()
