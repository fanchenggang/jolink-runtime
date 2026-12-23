---
name: jolink-java
description: "Use joLink MCP for Java development: fast selected-test feedback after edits, running or updating local applications, and investigating real JVM behavior in Maven or Gradle projects."
---

# Java development with joLink

Use joLink to obtain execution evidence for the user's Java task. Prefer its
persistent incremental compilation for repeated test and application feedback.
Keep the user's chosen scope: a request to explain code is not a request to run it.

## Verify implementation changes

For Java implementation tasks, include relevant verification before handoff rather
than waiting for a separate testing request. Choose evidence for the changed
behavior, not a confidence score or a mandatory sequence of tools:

- Non-behavioral edits: review the diff and relevant static constraints.
- Behavior covered by isolated tests: run relevant existing tests; add focused
  coverage where needed. Prefer `java_fast_test` for the supported selection.
- Runtime integration changes: exercise the relevant application behavior when
  isolated tests cannot establish it, using the known development/test setup.
- Unexplained failures: use logs/responses first, then debugger evidence as needed;
  rerun the relevant verification after fixing the cause.

Verify a coherent batch of edits, not every file write. Respect explicit user
opt-outs and project requirements. If joLink cannot perform the required check,
use the project's native checks and state what remains unverified. Do not turn a
verification task into tool installation or treat missing tools as test success.

## Keep the edit loop short

- For a coherent edit, use one relevant joLink check. Avoid repeating the same
  selection with Maven/Gradle after every edit. Keep native checks for the final
  version when needed, different release trees, build plugins, packaging, CI,
  explicit user requests and checks joLink cannot perform.
- For a compile-only check, default to `java_compile(project_path=..., scope="main")`
  in place of `mvn -DskipTests compile` or `gradle classes`. Use scope="test" for
  test-compile/testClasses. If you plan a selected test, run it directly.
  Avoid launching Maven in parallel for the same verification. Keep native checks
  for the release, plugin, packaging and other exceptions above.
- Independent projects can run concurrently. Keep tasks within a shared Maven
  reactor or Gradle build serial. Wait by test_run_id. For slow feedback use
  `java_fast_test(action="performance", project_path=...)` for persistent
  timings and cache hit rates. Use history for session-local outcomes.
- For a trusted one-off Java main, use `java_scratch(project_path=..., source_file=..., classpath="test")`.
  Use classpath="main" for production dependencies only. This executes real code
  in a separate JVM. Check exit_code and output. Both tools use test_run_id for
  java_status wait and java_fast_test result/cancel. Check tool availability first.
- Prefer action="run_grouped" for known tests in multiple modules. Use module
  directories and class globs such as "example.**.*Test" or "Billing*Test"
  for families of tests. Check matched_classes and actual outcomes.
- On failure, use rerun_failed to verify a targeted fix, then run the relevant
  wider selection before handoff. Per-run env and system_properties are inherited
  on rerun and apply only to the test JVM. Never paste secrets into arguments.

## How it works

- Native Maven/Gradle probes export resolved source roots, classpaths, compiler and
  processor settings. Supported source/resource preparation still uses the build
  system. Ordinary Java uses Eclipse JDT's Java Builder (ECJ). Gradle source
  sets with mixed JVM languages, additional output directories, or custom Java compile actions use
  native Gradle tasks, with separate test and application outputs. Neither
  path wraps a full test lifecycle on every edit.
- JDT keeps workspace/build state on disk, tracks source deltas and dependent
  modules, and reuses unchanged output. Main/test have separate compilation
  settings within one Worker. Cold or invalidated workspaces can require a full build.
- Tests execute in an independent JVM using the project's JUnit/TestNG libraries.
  An absent `compiled_source_count` is not zero: Gradle can compile without
  reporting an exact count.
  Application updates send compiled class bytes to the running JVM through JDWP
  `RedefineClasses`, or restart on those same outputs when HotSwap is unsuitable.
  Debugging observes actual JVM events, stacks and values. No running IDE is required.

## Verified workflow coverage

Real MCP/JVM regression coverage, as of September 2026, includes:

- Java 8, 11, 17 and 21, including different main/test language levels; Maven
  single-module and Reactor projects; Gradle 7.4.2, 8.10 and 8.14, including
  multi-project builds and Groovy/Kotlin build scripts.
- Selected JUnit 4/5 and TestNG tests; explicit/implicit annotation-processor
  paths and options, with tested Lombok and MapStruct combinations. Public-project
  checks include selected Spring Petclinic and MapStruct/Lombok workflows.
- Incremental dependency propagation, added/deleted sources, compile-error recovery,
  no-change reuse and cross-MCP reopening; HTTP-verified HotSwap, structural-change
  restart, timeout/background continuation, cancellation and JVM debug workflows.

These are tested examples, not a project/version allowlist. Try other ordinary
Java projects through the tools and use their actual diagnostics. Coverage does
not mean every plugin, processor or complete test suite was reproduced. ECJ/javac
source-compatibility differences, some older Lombok combinations, custom build
steps and untracked build inputs remain known gaps. Keep full build/CI validation
with the native build system; passing selected tests is not a substitute for it.

## Find the tools

Look for `java_fast_test`, `java_compile`, `java_scratch`, `java_application`, `java_status`, and `java_debugger`.
The host may add a server prefix to these names. If tools are deferred, use the
host's tool search or definition-loading facility to obtain the actual schema.
Read the relevant schema instead of inventing arguments from the name alone.

If joLink is missing or the installed release has an older interface, explain
the connection/version gap. Do not repeatedly reinstall it during development
or silently switch installation sources. Installation is a separate user task.

## Choose the shortest useful workflow

- **Selected tests:** use `java_fast_test` with the project directory and test
  class or `Class#method` selectors. `action` defaults to `run`. An application
  launch or IDEA run configuration is not required just to execute these tests.
- **Run an application:** use `java_application(action="launch")`. For project
  launch, supply `project_path` and `main_class`, or use an existing IDEA
  Application/Spring Boot configuration (`launch_name` selects one). IDEA is
  optional. Use `java_home` to select the application JDK;
  `app_args` and `vm_args` override imported launch arguments.
  Specify `build_system` when both Maven and Gradle are present and the authority
  is ambiguous.
- **Apply edits to a managed application:** use `java_application(action="restart")`.
  It detects source changes, incrementally compiles, prefers HotSwap, and restarts
  the JVM when HotSwap cannot apply the output. No explicit source list is needed.
  Check `apply_method`; HotSwap is not process or framework reinitialization.
  Use `hotswap=false` to rerun initialization or reload startup/framework state.
- **Explain runtime behavior:** start with test failures, actual responses and
  logs. Use `java_debugger` breakpoints or exception watches when deeper evidence
  is useful. With a managed HTTP trigger, `wait_mode="blocking"` combines arming,
  triggering and waiting. Use separate `arm`/`await` for an intervening external action.

Use the selected module directory when known. A unique Java test class can be
selected as `ServiceTest#works`. Prefer qualified selectors if already known.
For ambiguous names inspect `selector_matches` or use `discover` and narrow
the module. Check `preparation.resolved_selectors` for actual selections.

Explicit JDK paths take precedence. For Fast Test, `java_home` also supplies
the build JDK unless `build_java_home` is set. If a named IDEA SDK is too old
for a clear Maven or Gradle Java level, joLink can select a compatible installed
JDK without editing the IDE settings. Check `preparation.build_java_home`, `build_jdk_source`
and any `jdk_compatibility` diagnostics before overriding a project's JDK.
If the project already pins an incompatible JDK, pass the corrected argument.

Example — tool `java_fast_test` (replace the example project and selector):

```json
{"action":"run","project_path":"/path/to/project","tests":["example.ServiceTest#works"]}
```

Example — tool `java_application` (an application already managed by joLink):

```json
{"action":"restart"}
```

## Read results, then continue

- When blocked on the result, use `timeout=30`. When independent work remains,
  submit with `timeout=0`, do that work, then wait on the same ID for up to 30
  seconds. Avoid repeated short polls. Use terminal details already returned.
- After repairing a test failure, follow `rerun_action` if available. Check the
  original selection again before handoff. For incomplete selectors or setup
  errors, fix the cause and run the original selection.
- Before choosing a regression set, consider `java_fast_test(action="affected",
  project_path=..., changes="working_tree")` or `changes="base..head"`. For
  explicit changes, pass `source_files` instead. Review reasons and module paths,
  then run the selected tests. This is a lexical recommendation over the current
  checkout. Include indirect, integration and resource-related cases separately.
- For pre-commit verification use `action="verification_report", test_run_id=...`.
  Supply `native_reports` only for actual Maven Surefire or Gradle JUnit XML files
  under this project. Check source changes, head, native report age and counts.
  State the original build exit status separately. A missing, stale or unverified
  report gives no evidence of current native success. Run the native build when
  required. For slow runs check `slow_tests`, `preparation.changed_inputs` and
  `compare.duration_changes_ms`. Durations can overlap under parallel execution.


- Launch, restart and Fast Test wait up to `timeout`, capped at 30 seconds.
  Cold preparation can take minutes. For a pending task, follow the returned
  `next_action` with the original ID. On servers advertising `java_status(action="wait")`,
  pass `test_run_id`, `attempt_id` or `reload_id` as returned. On older servers
  observe the original task with `java_status(action="status")`.
  `previous_startup_ms` on launch/restart is a locally persisted JVM startup observation,
  excluding compilation, not a readiness guarantee; it can be null.
- `java_status(action="status")` is a compact overview. Follow its `next_action`
  or use `java_status(action="status", details=true)` for current launch/restart error details.
  Read build logs with `java_status(action="logs", source="build")`; logs default
  to application output when source is omitted. Do not fetch details on every poll.
- For HTTP applications, provide the actual `ready_port`. `starting` means wait;
  `unverified` is not a claim of readiness. TCP readiness is not endpoint correctness.
- Fast Test `run` includes compiler diagnostics when compilation has failed before
  the reply; use those errors directly. `java_status` stays compact. For errors
  after a timeout reply or failed-test details, follow `next_action` or call
  `java_fast_test(action="result", test_run_id=...)`; this reads the retained
  result without rerunning tests. Read details when needed, not on every poll.
  Servers exposing `history` retain the active task and the latest 20 finished runs per MCP session.
  `passed=false` is a test outcome;
  compilation/infrastructure errors are different. Report the tests actually run,
  not a claim that the entire project's build or test suite passed.
- After HotSwap, verify with a fresh request or relevant test. It does not rerun
  constructors/static initialization or reset existing framework state. Unknown
  HotSwap outcome is not definite failure; follow the returned guidance.
- `apply_method=deferred_load` means only unloaded classes were updated on disk,
  not redefined in the JVM. `deferred_classes` lists classes unloaded when checked;
  normal first use can load the new output. Verify through the intended application
  path, not forced class loading. New framework components may still require a restart.
- Use the returned `suspension_id` for inspection. Always resume or clean up a
  suspension you create. Redefined-class breakpoints can become stale; reset them
  against the current source when reported.
- If the installed schema includes `java_debugger(action="evaluate")`, use
  `expression` with the current `suspension_id` to inspect Java expressions in
  that frame. Results reuse the variables display. Method calls and assignments
  execute against real application state, not a copy; choose them deliberately.
  Compilation errors and target exceptions are different from a value result.
  An unknown execution outcome is not cancellation: do not automatically retry
  a timed-out expression or reuse its invalidated suspension.
- Cancel a Test with `java_fast_test(action="cancel", test_run_id=...)`. Stop only
  the managed application when the user's task calls for it; do not stop unrelated JVMs.

Keep the project's intended JDK and build settings.
Use normal Maven/Gradle for packaging, full lifecycle/CI validation, or work the
current joLink result shows it cannot perform. Report that concrete gap; do not
silently weaken the project to turn a rejected workflow into a claimed success.

## Development workflows available in the tool schema

- Given an editor location, use `java_fast_test(project_path=..., test_file=..., line=...)`.
  Lines start at 1. Read `resolved_location` and the actual test count. If the line
  is in a helper, choose a returned `runnable_tests` selector when it matches the task.
- For tests spanning modules, use `action="run_grouped"` with explicit module/test
  groups, or pass the selected tests at a Maven reactor root and inspect ambiguous
  matches. Read each module result and the totals.
- Compare two completed runs with `action="compare", baseline=..., current=...`.
  IDs are session-local. Export each `action="comparison_record"` before closing
  separate sessions, then pass the returned record objects. Check selection, JDK,
  framework and tests seen on only one side before interpreting changed outcomes.
- Diagnose slow tests using `preparation.model` (probe, disk, memory), the miss reason,
  phase timings and `compiled_source_count`. Compilation overlaps bootstrap time.
- Find selectors with java_fast_test(action="discover", project_path="/project").
  Filter package_prefix / class_name; page with offset / limit on discover or result.
  Dynamic factories are containers, not an enumeration of runtime instances.
- Inspect history (20 session-local records) and rerun_failed(test_run_id="...") after
  fixing source. Check rerun_of and rerun_expanded_selectors, not just eight visible traces.
  execution_timeout is the shared Runner budget (0.1–3600 seconds, default 300).
  MCP timeout only bounds the current wait, at most 30 seconds.
- Pass next_cursor back to java_status(action="logs") to read new output. Match source;
  inspect cursor_reset_reason and continue while has_more. Summaries can outlive log files.
- Declare processor input paths per module in .jolink.json:
  {"processor_inputs":{"main":["templates"],"test":["src/test/processor-inputs"]}}.
  Only explicit inputs are tracked; Fast Test and launch/restart share compiler state logic.
- For HTTP readiness, pass ready_http={"url":"http://127.0.0.1:8080/health","expected_status":200}.
  ready_port must match. Restart inherits; ready_http:null clears HTTP checking.
  A passing health endpoint is neither ongoing monitoring nor business acceptance.
- Breakpoints accept condition and per-wait hit_count. Boolean conditions run in the event
  thread's top frame and can mutate state. False resumes; errors retain suspension.
  step uses suspension_id, step_mode (into/over/out), optional step_excludes and existing
  wait modes/handles. Always use the new suspension ID returned by a step.
- apply_method="deferred_load" leaves unloaded classes on disk for normal future loading.
  Check redefined_classes / deferred_classes, then invoke the real application path;
  do not report deferred classes as already hot-swapped or behaviorally verified.
