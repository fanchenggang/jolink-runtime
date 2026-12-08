import os
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest

from java_support import open_mcp_session, temporary_stderr, reserve_local_port, require_real_mcp_java_e2e


@pytest.mark.mcp_java_e2e
def test_managed_deferred_and_mixed_hotswap(tmp_path):
    require_real_mcp_java_e2e()
    java = os.environ["JOLINK_TEST_JAVA17_HOME"]
    sources = tmp_path / "src/main/java"
    sources.mkdir(parents=True)
    (tmp_path / "pom.xml").write_text('''<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId><artifactId>deferred</artifactId><version>1</version>
<properties><maven.compiler.source>17</maven.compiler.source><maven.compiler.target>17</maven.compiler.target><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><version>3.11.0</version></plugin></plugins></build></project>''')
    def value(name, text, extra=""):
        (sources / f"{name}.java").write_text('public class '+name+' {public static String value() {return "'+text+'";} '+extra+'}')
    for name in ("Live", "Lazy", "LazyTwo"):
        value(name, "old")
    (sources / "Main.java").write_text('''public class Main {
 public static void main(String[] args) throws Exception {
  Live.value();
  com.sun.net.httpserver.HttpServer s=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress(Integer.parseInt(args[0])),0);
  s.createContext("/", e -> {try {String name=e.getRequestURI().getPath().substring(1);
   String v=name.equals("Live")?Live.value():(String)Class.forName(name).getMethod("value").invoke(null);
   byte[] b=v.getBytes("UTF-8");e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();
  }catch(Exception ex) {throw new RuntimeException(ex);}});s.start();
 }
}''')
    async def scenario():
        with temporary_stderr() as log:
            async with open_mcp_session(log) as session:
                async def call(tool="java_application", **args):
                    value = dict((await session.call_tool(tool, args)).structuredContent)
                    assert value.get("ok") is not False, value
                    return value
                port = reserve_local_port()
                initial = await call(action="launch", project_path=str(tmp_path), main_class="Main", app_args=[str(port)],
                                     java_home=java, build_java_home=java, ready_port=port, jdwp_port=reserve_local_port())
                while initial.get("launch_phase") != "runtime_active":
                    initial = await call("java_status", action="wait", attempt_id=initial["attempt_id"])
                pid = initial["pid"]
                async def read(name):
                    def get():
                        with urlopen(f"http://127.0.0.1:{port}/{name}", timeout=5) as r:
                            return r.read().decode()
                    return await anyio.to_thread.run_sync(get)
                async def restart():
                    result = await call(action="restart")
                    with anyio.fail_after(120):
                        while result.get("applied") is None:
                            result = await call("java_status", action="wait", reload_id=result["reload_id"])
                    return result
                value("Lazy", "deferred")
                deferred = await restart()
                assert deferred["apply_method"] == "deferred_load", deferred
                assert deferred["deferred_classes"] == ["Lazy"] and not deferred["redefined_classes"]
                assert (await call("java_status", action="status"))["pid"] == pid
                assert await read("Lazy") == "deferred"
                value("Live", "mixed")
                value("LazyTwo", "mixed-deferred")
                mixed = await restart()
                assert mixed["apply_method"] == "hotswap", mixed
                assert mixed["redefined_classes"] == ["Live"] and mixed["deferred_classes"] == ["LazyTwo"]
                assert (await call("java_status", action="status"))["pid"] == pid
                assert await read("Live") == "mixed" and await read("LazyTwo") == "mixed-deferred"
                value("Live", "structural", "public static int added() {return 1;}")
                structural = await restart()
                assert structural["apply_method"] == "restart", structural
                assert (await call("java_status", action="status"))["pid"] != pid
                assert await read("Live") == "structural"
                await call(action="stop")
    anyio.run(scenario)
