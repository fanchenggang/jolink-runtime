import os
import subprocess
from pathlib import Path

import anyio
import pytest

from java_support import open_mcp_session, temporary_stderr, reserve_local_port, require_real_mcp_java_e2e


@pytest.mark.mcp_java_e2e
def test_http_readiness_and_restart(tmp_path):
    require_real_mcp_java_e2e()
    java = Path(os.environ.get("JOLINK_TEST_JAVA17_HOME", os.environ["JAVA_HOME"]))
    marker = tmp_path / "ready"
    source = tmp_path / "Health.java"
    source.write_text('''public class Health {
 public static void main(String[] args) throws Exception {
  com.sun.net.httpserver.HttpServer s=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress(Integer.parseInt(args[0])),0);
  s.createContext("/health", e -> {int status=java.nio.file.Files.exists(java.nio.file.Paths.get(args[1]))?200:503; e.sendResponseHeaders(status,-1); e.close();});
  s.createContext("/redirect", e -> {e.getResponseHeaders().add("Location","/health");e.sendResponseHeaders(302,-1);e.close();});
  s.createContext("/slow", e -> {try {Thread.sleep(10000);}catch(InterruptedException ignored){} e.close();});
  s.createContext("/exit", e -> {System.exit(0);}); s.start();
 }
}''')
    subprocess.run([str(java / "bin/javac.exe"), str(source)], check=True)

    async def scenario():
        with temporary_stderr() as log:
            async with open_mcp_session(log) as session:
                async def call(tool, **args):
                    return dict((await session.call_tool(tool, args)).structuredContent)
                port = reserve_local_port()
                url = f"http://127.0.0.1:{port}/health"
                initial = await call("java_application", action="launch", main_class="Health", classpath=str(tmp_path),
                                     java_home=str(java), app_args=[str(port),str(marker)], jdwp_port=reserve_local_port(),
                                     ready_http={"url":url}, timeout=2)
                assert initial["ok"], initial
                with anyio.fail_after(30):
                    while True:
                        status = await call("java_status", action="status")
                        if status.get("readiness", {}).get("last_result") == "http_503":
                            break
                        await anyio.sleep(.1)
                assert status["startup_state"] == "starting", status
                stamp = status["readiness"]["last_checked_at"]
                assert (await call("java_status", action="status"))["readiness"]["last_checked_at"] == stamp
                marker.touch()
                with anyio.fail_after(15):
                    while (await call("java_status", action="status")).get("startup_state") != "ready":
                        await anyio.sleep(.1)
                restarted = await call("java_application", action="restart", timeout=20)
                assert restarted["startup_state"] == "ready", restarted
                assert restarted["readiness"]["type"] == "http"
                marker.unlink()
                cleared = await call("java_application", action="restart", ready_http=None, timeout=20)
                assert cleared["startup_state"] == "ready", cleared
                assert cleared["readiness"]["type"] == "tcp_port"
                await call("java_application", action="stop")
                marker.touch()
                for path, expected in [("missing", "http_404"), ("redirect", "http_302"), ("slow", None), ("exit", None)]:
                    port = reserve_local_port()
                    launched = await call("java_application", action="launch", main_class="Health", classpath=str(tmp_path),
                        java_home=str(java), app_args=[str(port),str(marker)], jdwp_port=reserve_local_port(),
                        ready_http={"url":f"http://127.0.0.1:{port}/{path}"}, timeout=0)
                    with anyio.fail_after(15):
                        while True:
                            status = await call("java_status", action="status")
                            observed = status.get("readiness", {}).get("last_result")
                            if path == "exit" and status.get("startup_state") == "failed": break
                            if expected and observed == expected: break
                            if path == "slow" and observed in {"TimeoutError", "ReadTimeout"}: break
                            await anyio.sleep(.1)
                    if path != "exit":
                        assert status["startup_state"] == "starting", status
                        assert status["running"], status
                    await call("java_application", action="stop")
    anyio.run(scenario)
