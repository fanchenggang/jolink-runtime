import os
import subprocess
from pathlib import Path

import anyio
import pytest

from java_support import open_mcp_session, temporary_stderr, reserve_local_port, require_real_mcp_java_e2e, source_line


SOURCE = '''import com.sun.net.httpserver.HttpServer;
import java.net.InetSocketAddress;
public class Steps {
 static int helper(int i) {
  int doubled = i * 2;
  return doubled;
 }
 static int calculate() {
  int sum = 0;
  for (int i=0; i<5; i++) {
   sum += helper(i); // stop
  }
  return sum;
 }
 static void slow() throws Exception {
  Thread.sleep(1500); // slow-step
  System.out.println("slow-finished");
 }
 public static void main(String[] args) throws Exception {
  HttpServer s=HttpServer.create(new InetSocketAddress(Integer.parseInt(args[0])),0);
  s.createContext("/slow", e -> {try {slow();e.sendResponseHeaders(200,-1);e.close();}catch(Exception ex){throw new RuntimeException(ex);}});
  s.createContext("/", e -> {calculate();e.sendResponseHeaders(200,-1);e.close();});s.setExecutor(java.util.concurrent.Executors.newCachedThreadPool());s.start();
 }
}'''


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("major", [8,17,21])
def test_conditions_and_steps(tmp_path, major):
    require_real_mcp_java_e2e()
    home = os.environ.get(f"JOLINK_TEST_JAVA{major}_HOME")
    if not home:
        pytest.skip(f"JDK {major} not configured")
    java = Path(home)
    source = tmp_path / "Steps.java"
    source.write_text(SOURCE)
    subprocess.run([str(java / "bin/javac.exe"), "-g", str(source)], check=True)

    async def scenario():
        with temporary_stderr() as log:
            async with open_mcp_session(log) as session:
                async def call(**args):
                    value = dict((await session.call_tool("java_debugger", args)).structuredContent)
                    return value
                port = reserve_local_port()
                url = f"http://127.0.0.1:{port}/"
                launch = dict((await session.call_tool("java_application", {"action":"launch", "main_class":"Steps", "classpath":str(tmp_path), "java_home":home,
                    "jdwp_port":reserve_local_port(), "ready_port":port, "app_args":[str(port)]})).structuredContent)
                assert launch["ok"], launch
                bp = await call(action="breakpoint", class_pattern="Steps", line=source_line(SOURCE,"// stop"), condition="i == 3", hit_count=3)
                assert bp["ok"], bp
                hit = await call(action="wait_event", timeout=25, http_trigger={"method":"GET","url":url})
                assert hit["ok"] and hit["status"] == "breakpoint_hit" and hit["hit_count"] == 4, hit
                old = hit["suspension_id"]
                into = await call(action="step", suspension_id=old, step_mode="into", timeout=5)
                assert into["ok"] and into["location"]["method"].startswith("helper("), into
                assert (await call(action="stack", suspension_id=old))["ok"] is False
                over = await call(action="step", suspension_id=into["suspension_id"], step_mode="over", timeout=5)
                assert over["ok"] and over["location"]["line"] == source_line(SOURCE,"return doubled"), over
                out = await call(action="step", suspension_id=over["suspension_id"], step_mode="out", timeout=5)
                assert out["ok"] and out["location"]["method"].startswith("calculate("), out
                assert (await call(action="resume", suspension_id=out["suspension_id"]))["ok"]
                await call(action="breakpoint", bp_action="remove", breakpoint_id=bp["breakpoint_id"])
                for expression, code in [("1", "CONDITION_NOT_BOOLEAN"), ("1 / 0 == 0", "EVALUATION_EXCEPTION"), ("doesNotExist", "EVALUATION_COMPILE_FAILED")]:
                    bp = await call(action="breakpoint", class_pattern="Steps", line=source_line(SOURCE,"// stop"), condition=expression)
                    hit = await call(action="wait_event", timeout=15, http_trigger={"method":"GET","url":url})
                    assert hit["ok"] is False and hit["error_code"] == code, hit
                    assert (await call(action="stack", suspension_id=hit["suspension_id"]))["ok"]
                    await call(action="resume", suspension_id=hit["suspension_id"])
                    await call(action="breakpoint", bp_action="remove", breakpoint_id=bp["breakpoint_id"])
                bp = await call(action="breakpoint", class_pattern="Steps", line=source_line(SOURCE,"// stop"), condition="false")
                missed = await call(action="wait_event", timeout=2, http_trigger={"method":"GET","url":url})
                assert missed.get("suspension_id") is None, missed
                await call(action="breakpoint", bp_action="remove", breakpoint_id=bp["breakpoint_id"])
                bp = await call(action="breakpoint", class_pattern="Steps", line=source_line(SOURCE,"// slow-step"))
                hit = await call(action="wait_event", timeout=10, http_trigger={"method":"GET","url":url+"slow"})
                assert hit["ok"] and hit.get("suspension_id"), hit
                armed = await call(action="step", suspension_id=hit["suspension_id"], step_mode="over", wait_mode="arm", timeout=10)
                assert armed["ok"] and armed.get("wait_handle"), armed
                clean = await call(action="cleanup_debug_state")
                assert clean["ok"], clean
                await anyio.sleep(1.6)
                assert not (await call(action="stack", suspension_id=hit["suspension_id"]))["ok"]
                # Cleanup must leave an ordinary request usable on another
                # HTTP worker, with no late step event suspending it.
                import httpx
                async with httpx.AsyncClient(trust_env=False) as client:
                    assert (await client.get(url, timeout=5)).status_code == 200
                await session.call_tool("java_application", {"action":"stop"})
    anyio.run(scenario)
