"""Real MCP before/after measurements; fixtures and counters are isolated."""
import argparse
import json
import os
import socket
import sys
import tempfile
import time
from pathlib import Path

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


BOOT = """import pathlib,shutil,os,json,runpy,time
counts={}
def wrap(owner,name,key):
 original=getattr(owner,name)
 def tracked(*args,**kwargs):
  counts[key]=counts.get(key,0)+1
  return original(*args,**kwargs)
 setattr(owner,name,tracked)
for owner,name,key in [(pathlib.Path,'read_bytes','read_bytes'),(pathlib.Path,'write_bytes','write_bytes'),(pathlib.Path,'stat','path_stat'),(os,'scandir','scandir'),(shutil,'copyfile','copyfile')]: wrap(owner,name,key)
def timed(owner,name,key):
 original=getattr(owner,name)
 def tracked(*args,**kwargs):
  start=time.perf_counter()
  try: return original(*args,**kwargs)
  finally: counts[key]=counts.get(key,0)+(time.perf_counter()-start)*1000
 setattr(owner,name,tracked)
from jolink_runtime.launch import configuration_inputs
timed(configuration_inputs,'build_configuration_stamps','model_check_ms')
timed(configuration_inputs,'preparation_stamps','resource_check_ms')
from jolink_runtime.launch.jdt_compile_session import PersistentJdtCompileSession
timed(PersistentJdtCompileSession,'workspace_source_changes','source_scan_ms')
timed(PersistentJdtCompileSession,'compile','compiler_request_ms')
from jolink_runtime.launch.fast_test import FastTestRunner
timed(FastTestRunner,'run','runner_start_and_execute_ms')
from jolink_runtime.adapters.java.process_manager import ProcessManager
timed(ProcessManager,'start','jvm_start_ms')
from jolink_runtime.server.mcp_server import RuntimeMCPBoundary
original=RuntimeMCPBoundary.call_tool
async def call(self,*args,**kwargs):
 result=await original(self,*args,**kwargs)
 pathlib.Path(os.environ['JOLINK_BENCH_COUNTS']).write_text(json.dumps(counts))
 return result
RuntimeMCPBoundary.call_tool=call
from jolink_runtime.transport import stdio
if hasattr(stdio, 'serve'): stdio.serve()
else: runpy.run_module('jolink_runtime.transport.stdio',run_name='__main__')
"""


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value, encoding="utf-8")


def fixture(root, system, multi, gradle, repository):
    target = root / "app" if multi else root
    library = root / "lib" if multi else root
    properties = '<properties><maven.compiler.source>17</maven.compiler.source><maven.compiler.target>17</maven.compiler.target><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>'
    if system == "maven":
        dependencies = '<dependency><groupId>example</groupId><artifactId>lib</artifactId><version>1</version></dependency>' if multi else ''
        if multi:
            write(root / "pom.xml", '<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId><artifactId>root</artifactId><version>1</version><packaging>pom</packaging><modules><module>lib</module><module>app</module></modules>'+properties+'</project>')
            write(library / "pom.xml", '<project><modelVersion>4.0.0</modelVersion><parent><groupId>example</groupId><artifactId>root</artifactId><version>1</version></parent><artifactId>lib</artifactId></project>')
        parent = '<parent><groupId>example</groupId><artifactId>root</artifactId><version>1</version></parent>' if multi else '<groupId>example</groupId><version>1</version>'
        write(target / "pom.xml", '<project><modelVersion>4.0.0</modelVersion>'+parent+'<artifactId>app</artifactId>'+properties+'<dependencies>'+dependencies+'<dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency></dependencies></project>')
    else:
        write(root / "settings.gradle", "rootProject.name='bench'\n" + ("include 'lib','app'\n" if multi else ""))
        junit = (repository / "junit/junit/4.13.2/junit-4.13.2.jar").as_posix()
        hamcrest = (repository / "org/hamcrest/hamcrest-core/1.3/hamcrest-core-1.3.jar").as_posix()
        common = "apply plugin:'java'\nsourceCompatibility=17\ntargetCompatibility=17\ndependencies {testImplementation files('"+junit+"','"+hamcrest+"')}\n"
        write(root / "build.gradle", "subprojects {"+common+"}\nproject(':app') {dependencies {implementation project(':lib')}}" if multi else common)
        write(root / "gradlew.bat", f'@call "{gradle}" %*\n')
        write(root / "gradle/wrapper/gradle-wrapper.properties", "distributionUrl=https\\://services.gradle.org/distributions/gradle-8.10-bin.zip\n")
    source = library / "src/main/java/example/Helper.java"
    write(source, 'package example; public class Helper {public static int value() {return 1;}}')
    write(target / "src/main/java/example/Main.java", '''package example; public class Main {public static void main(String[] args)throws Exception {
 java.net.ServerSocket server=new java.net.ServerSocket(Integer.parseInt(args[0]));
 while(true){java.net.Socket s=server.accept();s.getOutputStream().write(Integer.toString(Helper.value()).getBytes("UTF-8"));s.close();}
}}''')
    write(target / "src/test/java/example/ValueTest.java", 'package example; public class ValueTest {@org.junit.Test public void value() {org.junit.Assert.assertTrue(Helper.value()>0);}}')
    for i in range(300):
        write(library / f"src/main/java/example/Leaf{i}.java", f'package example; public class Leaf{i} {{}}')
        write(target / f"src/main/resources/group{i // 20}/file{i}.txt", "payload" * 128)
    return target, source


async def measure(args):
    reports = []
    for system in ("maven", "gradle"):
        for multi in (False, True):
            with tempfile.TemporaryDirectory(prefix="jolink-measure-") as folder:
                root = Path(folder)
                target, source = fixture(root / "project", system, multi, args.gradle, args.maven_repository)
                counts = root / "counts.json"
                env = {**os.environ, "JAVA_HOME":str(args.jdk), "PATH":str(args.jdk / "bin")+os.pathsep+os.environ["PATH"],
                       "PYTHONPATH": str(args.repository / "src"), "JOLINK_BENCH_COUNTS":str(counts)}
                rows = []
                with (root / "mcp.log").open("w", encoding="utf-8") as log:
                    async with stdio_client(StdioServerParameters(command=sys.executable,args=["-c",BOOT],cwd=args.repository,env=env),errlog=log) as streams:
                        async with ClientSession(*streams) as session:
                            await session.initialize()
                            async def call(tool, arguments):
                                value = dict((await session.call_tool(tool, arguments)).structuredContent)
                                if value.get("ok") is False:
                                    raise RuntimeError(value)
                                return value
                            async def operation(kind, index):
                                before = json.loads(counts.read_text()) if counts.exists() else {}
                                start = time.perf_counter()
                                if kind == "test":
                                    value = await call("java_fast_test", {"project_path":str(target),"tests":["example.ValueTest"],"java_home":str(args.jdk),"build_java_home":str(args.jdk)})
                                    while value.get("status") != "completed":
                                        await anyio.sleep(.05)
                                        value = await call("java_fast_test", {"action":"result","test_run_id":value["test_run_id"]})
                                    value = await call("java_fast_test", {"action":"result","test_run_id":value["test_run_id"]})
                                elif kind == "launch":
                                    value = await call("java_application", {"action":"launch","project_path":str(target),"main_class":"example.Main","app_args":[str(app_port)],"ready_port":app_port,"jdwp_port":port(),"java_home":str(args.jdk),"build_java_home":str(args.jdk)})
                                    while value.get("launch_phase") != "runtime_active":
                                        await anyio.sleep(.05)
                                        value = await call("java_status", {"action":"status","details":True})
                                else:
                                    value = await call("java_application", {"action":"restart"})
                                    while value.get("applied") is None:
                                        await anyio.sleep(.05)
                                        status = await call("java_status", {"action":"status","details":True})
                                        value = status.get("last_reload") or value
                                elapsed = (time.perf_counter() - start)*1000
                                after = json.loads(counts.read_text())
                                rows.append({"kind":kind,"sample":index,"wall_ms":round(elapsed,2),
                                             "io":{k:after[k]-before.get(k,0) for k in after if not k.endswith('_ms')},
                                             "phases_ms":{k:round(after[k]-before.get(k,0),3) for k in after if k.endswith('_ms')},
                                             "compiled":value.get("compiled_source_count"),"compile_ms":value.get("compile_ms"),"product_timing_ms":value.get("product_timing_ms")})
                                return value
                            app_port = port()
                            await operation("test",-1)
                            await operation("launch",-1)
                            for i in range(args.samples):
                                await operation("test",i)
                                await operation("restart",i)
                                await call("java_application", {"action":"stop"})
                                await operation("launch",i)
                                write(source, 'package example; public class Helper {public static int value() {return '+str(i+2)+';}}')
                                await operation("incremental",i)
                                await operation("test",i+args.samples)
                            await call("java_application", {"action":"stop"})
                reports.append({"system":system,"multi":multi,"rows":rows})
                args.output.write_text(json.dumps(reports,indent=2),encoding="utf-8")
                print(json.dumps({"finished":system,"multi":multi}),flush=True)
    return reports


if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--repository",type=Path,required=True)
    p.add_argument("--jdk",type=Path,required=True)
    p.add_argument("--gradle",type=Path,required=True)
    p.add_argument("--maven-repository",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--samples",type=int,default=5)
    anyio.run(measure,p.parse_args())
