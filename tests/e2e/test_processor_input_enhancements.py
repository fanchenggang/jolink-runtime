"""Native and real MCP evidence for external inputs and generated Lombok sources."""

import json
import os
import shutil
import subprocess
import uuid
import zipfile
from pathlib import Path
from urllib.request import urlopen

import anyio
import pytest

from java_support import open_mcp_session, temporary_stderr, reserve_local_port, require_real_mcp_java_e2e


@pytest.mark.mcp_java_e2e
@pytest.mark.parametrize("system", ["maven", "gradle"])
@pytest.mark.parametrize("multi", [False, True])
def test_external_input_generated_lombok_both_product_paths(tmp_path, system, multi):
    require_real_mcp_java_e2e()
    java = Path(os.environ.get("JOLINK_TEST_JAVA17_HOME", os.environ["JAVA_HOME"]))
    env = {**os.environ, "JAVA_HOME": str(java), "PATH": str(java / "bin") + os.pathsep + os.environ["PATH"]}
    repository = Path(os.environ.get("JOLINK_TEST_MAVEN_REPOSITORY", str(Path.home() / ".m2/repository")))
    lombok = repository / "org/projectlombok/lombok/1.18.46/lombok-1.18.46.jar"
    assert lombok.is_file(), lombok
    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    def command(args, cwd=tmp_path):
        result = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
        assert result.returncode == 0, result.stdout + result.stderr
    generator = tmp_path / "processor/Generator.java"
    write(generator, '''package processor;
import java.util.*; import java.nio.file.*; import javax.annotation.processing.*; import javax.lang.model.*; import javax.lang.model.element.*;
@SupportedAnnotationTypes("*") @SupportedSourceVersion(SourceVersion.RELEASE_17) @SupportedOptions("input")
public class Generator extends AbstractProcessor {
 boolean written;
 public boolean process(Set<? extends TypeElement> a, RoundEnvironment r) {
  if(written || r.processingOver() || r.getRootElements().stream().noneMatch(e -> e.getSimpleName().contentEquals("Main"))) return false;
  written=true;
  try { String value=Files.readString(Paths.get(processingEnv.getOptions().get("input"))).trim();
   try(java.io.Writer w=processingEnv.getFiler().createSourceFile("generated.Value").openWriter()) {
    w.write("package generated; @lombok.Data public class Value { private String label=\\\""+value+"\\\"; }");
   }
   if(value.equals("alpha")) try(java.io.Writer w=processingEnv.getFiler().createSourceFile("generated.Obsolete").openWriter()) {
    w.write("package generated; public class Obsolete {}");
   }
  } catch(Exception e) { throw new RuntimeException(e); }
  return false;
 }
}''')
    classes = tmp_path / "processor/classes"
    classes.mkdir()
    command([str(java / "bin/javac.exe"), "-d", str(classes), str(generator)])
    jar = tmp_path / "processor.jar"
    with zipfile.ZipFile(jar, "w") as archive:
        for path in classes.rglob("*.class"):
            archive.write(path, path.relative_to(classes).as_posix())
        archive.writestr("META-INF/services/javax.annotation.processing.Processor", "processor.Generator\n")
    reactor = tmp_path / "project"
    project = reactor / "app" if multi else reactor
    write(project / "input.txt", "alpha")
    write(project / ".jolink.json", json.dumps({"processor_inputs": {"main": ["input.txt"]}}))
    write(project / "lombok.config", "import lombok-settings.config\nconfig.stopBubbling=true\n")
    write(project / "lombok-settings.config", "lombok.accessors.chain=true\n")
    write(project / "src/main/java/example/Main.java", '''package example;
public class Main {
 public static String value() {
  generated.Value v=new generated.Value(); boolean exists;
  try {Class.forName("generated.Obsolete");exists=true;}catch(ClassNotFoundException e){exists=false;}
  if(exists != v.getLabel().equals("alpha")) throw new IllegalStateException("stale or missing generated class");
  return v.setLabel(v.getLabel()).getLabel();
 }
 public static void main(String[] args) throws Exception {
  com.sun.net.httpserver.HttpServer server=com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress(Integer.parseInt(args[0])),0);
  server.createContext("/", e -> {byte[] b=value().getBytes("UTF-8");e.sendResponseHeaders(200,b.length);e.getResponseBody().write(b);e.close();}); server.start();
 }
}''')
    write(project / "src/test/java/example/InputTest.java", '''package example; public class InputTest {
 @org.junit.Test public void generated() throws Exception {
  org.junit.Assert.assertEquals(java.nio.file.Files.readString(java.nio.file.Paths.get("input.txt")).trim(), Main.value());
 }
}''')
    if system == "maven":
        group = "io.jolink.inputs.p" + uuid.uuid4().hex
        command([shutil.which("mvn"), "-q", "org.apache.maven.plugins:maven-install-plugin:3.1.2:install-file",
                 f"-Dfile={jar}", f"-DgroupId={group}", "-DartifactId=processor", "-Dversion=1", "-Dpackaging=jar"])
        write(project / "pom.xml", f'''<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId><artifactId>inputs</artifactId><version>1</version>
<properties><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding><maven.compiler.source>17</maven.compiler.source><maven.compiler.target>17</maven.compiler.target></properties>
<dependencies><dependency><groupId>org.projectlombok</groupId><artifactId>lombok</artifactId><version>1.18.46</version><scope>provided</scope></dependency>
<dependency><groupId>junit</groupId><artifactId>junit</artifactId><version>4.13.2</version><scope>test</scope></dependency></dependencies>
<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><version>3.11.0</version><configuration>
<generatedSourcesDirectory>${{project.build.directory}}/custom-generated</generatedSourcesDirectory>
<annotationProcessorPaths><path><groupId>{group}</groupId><artifactId>processor</artifactId><version>1</version></path>
<path><groupId>org.projectlombok</groupId><artifactId>lombok</artifactId><version>1.18.46</version></path></annotationProcessorPaths>
<compilerArgs><arg>-Ainput=${{project.basedir}}/input.txt</arg></compilerArgs></configuration></plugin>
<plugin><artifactId>maven-surefire-plugin</artifactId><version>3.2.5</version></plugin></plugins></build></project>''')
        native = [shutil.which("mvn"), "-q", "clean", "test"]
    else:
        gradle = os.environ.get("JOLINK_FAST_TEST_GRADLE")
        if not gradle:
            pytest.skip("JOLINK_FAST_TEST_GRADLE is required")
        write(project / "gradlew.bat", f'@call "{gradle}" %*\r\n')
        write(project / "gradle/wrapper/gradle-wrapper.properties", "distributionUrl=https\\://services.gradle.org/distributions/gradle-8.10-bin.zip\n")
        write(project / "settings.gradle", "rootProject.name='inputs'\n")
        junit = repository / "junit/junit/4.13.2/junit-4.13.2.jar"
        hamcrest = repository / "org/hamcrest/hamcrest-core/1.3/hamcrest-core-1.3.jar"
        write(project / "build.gradle", f'''plugins {{ id 'java' }}
java {{ sourceCompatibility='17'; targetCompatibility='17' }}
dependencies {{ compileOnly files('{lombok.as_posix()}'); annotationProcessor files('{jar.as_posix()}','{lombok.as_posix()}'); testImplementation files('{junit.as_posix()}','{hamcrest.as_posix()}') }}
tasks.withType(JavaCompile).configureEach {{ options.encoding='UTF-8' }}
compileJava {{ options.compilerArgs += ['-Ainput='+file('input.txt').absolutePath]; options.generatedSourceOutputDirectory=file('build/custom-generated') }}
''')
        native = [gradle, "--no-daemon", "clean", "test"]
    if multi:
        write(reactor / "lib/src/main/java/example/Library.java", "package example; public class Library {public static String identity(String s){return s;}}")
        main = project / "src/main/java/example/Main.java"
        main.write_text(main.read_text(encoding="utf-8").replace("return v.setLabel(v.getLabel()).getLabel();", "return Library.identity(v.setLabel(v.getLabel()).getLabel());"), encoding="utf-8")
        if system == "maven":
            write(reactor / "pom.xml", '<project><modelVersion>4.0.0</modelVersion><groupId>example</groupId><artifactId>root</artifactId><version>1</version><packaging>pom</packaging><modules><module>lib</module><module>app</module></modules><properties><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding><maven.compiler.source>17</maven.compiler.source><maven.compiler.target>17</maven.compiler.target></properties></project>')
            parent = '<parent><groupId>example</groupId><artifactId>root</artifactId><version>1</version></parent>'
            write(reactor / "lib/pom.xml", '<project><modelVersion>4.0.0</modelVersion>'+parent+'<artifactId>lib</artifactId></project>')
            pom = project / "pom.xml"
            pom.write_text(pom.read_text(encoding="utf-8").replace('</modelVersion>', '</modelVersion>'+parent, 1).replace('<dependencies>', '<dependencies><dependency><groupId>example</groupId><artifactId>lib</artifactId><version>1</version></dependency>', 1), encoding="utf-8")
        else:
            (project / "settings.gradle").unlink()
            (project / "gradlew.bat").unlink()
            (project / "gradle/wrapper/gradle-wrapper.properties").unlink()
            write(reactor / "settings.gradle", "rootProject.name='inputs-root'\ninclude 'lib','app'\n")
            write(reactor / "build.gradle", "subprojects {apply plugin:'java'; sourceCompatibility=17; targetCompatibility=17}\nproject(':app') {dependencies {implementation project(':lib')}}\n")
            write(reactor / "gradlew.bat", f'@call "{gradle}" %*\r\n')
            write(reactor / "gradle/wrapper/gradle-wrapper.properties", "distributionUrl=https\\://services.gradle.org/distributions/gradle-8.10-bin.zip\n")
    command(native, reactor)
    output = (project / ("target" if system == "maven" else "build")).resolve()
    assert output.parent == project.resolve()
    shutil.rmtree(output)

    async def scenario():
        for reopened in (0, 1, 2):
            if reopened == 2:
                (project / "input.txt").write_text("delta")
            with temporary_stderr() as log:
                async with open_mcp_session(log, environment=env) as session:
                    async def call(tool, **args):
                        value = dict((await session.call_tool(tool, args)).structuredContent)
                        with (tmp_path / "transcript.jsonl").open("a") as stream:
                            stream.write(json.dumps({"tool":tool,"args":args,"result":value}) + "\n")
                        return value
                    async def tests(passed=True):
                        value = await call("java_fast_test", project_path=str(project), tests=["example.InputTest"], java_home=str(java), build_java_home=str(java))
                        with anyio.fail_after(240):
                            while value.get("status") in {"starting","bootstrapping","compiling","running"}:
                                value = await call("java_status", action="wait", test_run_id=value["test_run_id"], timeout=30)
                        value = await call("java_fast_test", action="result", test_run_id=value["test_run_id"])
                        if passed:
                            assert value.get("passed") is True, json.dumps(value)
                        else:
                            assert value.get("ok") is False, json.dumps(value)
                        return value
                    async def restart():
                        changed = await call("java_application", action="restart")
                        with anyio.fail_after(180):
                            while changed.get("applied") is None and changed.get("ok") is not False:
                                changed = await call("java_status", action="wait", reload_id=changed["reload_id"])
                        return changed
                    first = await tests()
                    if reopened:
                        if reopened == 1:
                            assert first["compiled_source_count"] == 0, first
                        else:
                            assert first["compiled_source_count"] > 0, first
                            port = reserve_local_port()
                            launched = await call("java_application", action="launch", project_path=str(project), main_class="example.Main", app_args=[str(port)],
                                ready_http={"url":f"http://127.0.0.1:{port}/"}, java_home=str(java), build_java_home=str(java), jdwp_port=reserve_local_port())
                            with anyio.fail_after(180):
                                while launched.get("launch_phase") not in {"runtime_active", "failed"}:
                                    launched = await call("java_status", action="wait", attempt_id=launched["attempt_id"])
                            assert launched.get("ok") is True, launched
                            def current():
                                with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                                    return response.read().decode()
                            assert await anyio.to_thread.run_sync(current) == "delta"
                            await call("java_application", action="stop")
                        continue
                    assert (await tests())["compiled_source_count"] == 0
                    port = reserve_local_port()
                    started = await call("java_application", action="launch", project_path=str(project), main_class="example.Main", app_args=[str(port)], ready_port=port, ready_http={"url":f"http://127.0.0.1:{port}/"},
                                         java_home=str(java), build_java_home=str(java), jdwp_port=reserve_local_port())
                    with anyio.fail_after(180):
                        while started.get("launch_phase") not in {"runtime_active","failed"}:
                            started = await call("java_status", action="wait", attempt_id=started["attempt_id"])
                    assert started.get("ok") is True, started
                    def value():
                        with urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
                            return response.read().decode()
                    assert await anyio.to_thread.run_sync(value) == "alpha"
                    invalid = await call("java_application", action="restart", ready_port=port+1)
                    assert invalid.get("error_code") == "INVALID_ARGUMENT", invalid
                    assert await anyio.to_thread.run_sync(value) == "alpha"
                    (project / "input.txt").write_text("beta")
                    assert (await tests())["compiled_source_count"] > 0
                    changed = await restart()
                    assert changed.get("applied") is True, changed
                    assert await anyio.to_thread.run_sync(value) == "beta"
                    # Delete/recreate only a declared input; both entry points
                    # must expose the processor failure, then recover.
                    (project / "input.txt").unlink()
                    await tests(passed=False)
                    failed = await restart()
                    assert failed.get("applied") is False, failed
                    assert await anyio.to_thread.run_sync(value) == "beta"
                    (project / "input.txt").write_text("gamma")
                    assert (await tests())["compiled_source_count"] > 0
                    assert (await restart())["applied"] is True
                    assert await anyio.to_thread.run_sync(value) == "gamma"
                    # The generated source has no native file. An imported
                    # Lombok configuration must still change its setter type.
                    (project / "lombok-settings.config").write_text("lombok.accessors.chain=false\n")
                    await tests(passed=False)
                    assert (await restart())["applied"] is False
                    (project / "lombok-settings.config").write_text("lombok.accessors.chain=true\n")
                    assert (await tests())["compiled_source_count"] > 0
                    assert (await restart())["applied"] is True
                    assert await anyio.to_thread.run_sync(value) == "gamma"
                    await call("java_application", action="stop")
    anyio.run(scenario)
