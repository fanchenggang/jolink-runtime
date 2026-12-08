"""Exercise log cursor ownership and process changes through real MCP."""
import os
import subprocess
from pathlib import Path

import anyio
import httpx
import pytest

from java_support import open_mcp_session, temporary_stderr, reserve_local_port, require_real_mcp_java_e2e


@pytest.mark.mcp_java_e2e
def test_incremental_application_log_and_restart(tmp_path):
    require_real_mcp_java_e2e()
    java = Path(os.environ["JOLINK_TEST_JAVA17_HOME"])
    source = tmp_path / "Logging.java"
    source.write_text('''public class Logging {
 public static void main(String[] a) throws Exception {
  com.sun.net.httpserver.HttpServer s=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress(Integer.parseInt(a[0])),0);
  s.createContext("/", e -> {System.out.println("中文日志");System.out.flush();e.sendResponseHeaders(200,-1);e.close();});
  System.out.println("started");s.start();
 }
}''', encoding="utf-8")
    subprocess.run([str(java / "bin/javac.exe"), "-encoding", "UTF-8", str(source)], check=True)

    async def scenario():
        with temporary_stderr() as log:
            async with open_mcp_session(log) as session:
                async def call(tool="java_status", **args):
                    return dict((await session.call_tool(tool, args)).structuredContent)
                port = reserve_local_port()
                started = await call("java_application", action="launch", main_class="Logging", classpath=str(tmp_path),
                    java_home=str(java), vm_args=["-Dfile.encoding=UTF-8"], app_args=[str(port)], ready_port=port, jdwp_port=reserve_local_port())
                assert started["ok"], started
                initial = await call(action="logs")
                cursor = initial["next_cursor"]
                assert (await call(action="logs", cursor=cursor))["lines"] == []
                async with httpx.AsyncClient(trust_env=False) as client:
                    assert (await client.get(f"http://127.0.0.1:{port}/")).status_code == 200
                with anyio.fail_after(5):
                    while True:
                        added = await call(action="logs", cursor=cursor)
                        if "中文日志" in "".join(added["lines"]): break
                        await anyio.sleep(.05)
                assert "started" not in "".join(added["lines"]), added
                cursor = added["next_cursor"]
                assert (await call("java_application", action="restart"))["ok"]
                reset = await call(action="logs", cursor=cursor)
                assert reset["cursor_reset_reason"] == "log_replaced", reset
                assert "started" in "".join(reset["lines"]), reset
                assert not (await call(action="logs", cursor="foreign-session"))["ok"]
                await call("java_application", action="stop")
    anyio.run(scenario)
