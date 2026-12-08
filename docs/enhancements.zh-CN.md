# 功能增强：接口与验收说明

以下接口适用于工具列表中包含相应 action 的 joLink 版本。

## JDK、测试定位和进程退出诊断

Fast Test 找不到构建 JDK 时，`configured_reference` 和 `jdk_candidates` 给出项目引用、实际检查的目录、来源和排除原因。没有候选目录时查看 `discovery_reason`。按 `jdk_argument` 提示，在 `retry_arguments` 里修正对应的 JDK 路径，再通过 `java_fast_test` 提交整组参数。应用启动时的相同诊断位于 `launch_error`。编译目标与所选 JDK 冲突时，`jdk_compatibility` 给出目标版本和实测版本。

Maven 无法定位测试模块，或 Runner 按短类名查找测试失败时，`selector_matches` 按原选择器列出模块与带包名的类。整组测试只匹配一个模块且模块内类名唯一时，`retry_arguments` 给出可提交的参数，保留已指定的 JDK、Maven 配置和方法后缀。类名匹配使用构建提供的测试源码，方法由测试框架执行验证。后台任务可以通过原运行 ID 的 `result` 读取这些字段。

stdio 启动器使用独立父进程观察 MCP。异常退出写入本机私有日志 `mcp.log`，事件名为 `mcp.process.exit`。JDT Worker 通道异常关闭写入 `jdt.worker.stream_closed`。记录包含 PID、最后观察到的操作、可取得的退出码和脱敏后的 stderr 尾部。Windows 的默认日志路径为 `%LOCALAPPDATA%/jolink-runtime/logs/mcp.log`。退出码为 null 表示通道关闭时尚未观察到进程退出。宿主同时终止观察进程或已关闭日志时，退出记录可能缺失。

## 按行运行、模块分组和结果比较

以下参数直接传给 `java_fast_test`。

~~~json
{"project_path":"/repo","test_file":"app/src/test/java/example/OrderTest.java","line":24}
{"action":"run_grouped","project_path":"/repo","groups":[{"project_path":"app","tests":["example.OrderTest"]},{"project_path":"core","tests":["example.PriceTest#rounds"]}]}
{"action":"compare","baseline":"test_before","current":"test_after"}
{"action":"comparison_record","test_run_id":"test_before"}
~~~

行号从 1 开始。JDT 解析所在方法，再由项目测试框架确认选择器。结果给出 `resolved_location` 和实际运行数量。辅助方法和无法唯一定位的行返回 `runnable_tests` 候选。跨模块可显式给出模块列表，或在 Maven reactor 根目录给出 `tests` 自动归属。模块按顺序运行，`groups` 包含各模块结果，总数在顶层。

比较基于框架报告的用例标识。仅两边都运行过的用例才会进入新增失败、持续失败或恢复列表。只出现在一侧的用例单列，并报告选择范围、框架、构建 JDK、测试 JVM 等差异。JUnit 5 使用框架的 unique ID；改变参数顺序可能改变实例的含义。TestNG 数据提供器的多次调用按类和方法汇总，任一次失败即标记该方法失败。使用不同 MCP 会话时，先分别导出 `record`，再把两个对象传给 `compare`。

`preparation.model` 标识本次使用内存模型、磁盘模型或重新 Probe；重新建模时查看 `reason`。冷启动可分别查看 Probe、工作区准备、Worker 启动和首次编译耗时。`bootstrap_ms` 已含这些阶段，勿重复累加。

## 测试发现、历史和失败重跑

以下调用使用 java_fast_test：

~~~json
{"action":"discover","project_path":"/project/app","package_prefix":"example","class_name":"ServiceTest","offset":0,"limit":100}
{"action":"history","project_path":"/project/app"}
{"action":"rerun_failed","test_run_id":"test_original","execution_timeout":300}
{"action":"result","test_run_id":"test_discovery","offset":100,"limit":100}
~~~

发现范围为目标模块，依赖模块仍参与编译。Runner 使用项目实际的 JUnit 4、
JUnit 5 或 TestNG，不执行测试方法；框架发现本身可能执行扩展、Runner
构造器等框架代码。动态工厂仅返回发现时已知的容器，不列举运行时动态实例。
kind 区分方法、容器或扩大后的类选择器，module_path 表明归属。

execution_timeout 默认 300 秒，范围 0.1～3600 秒，仅约束 Runner；
各 execution 和每批最多 64 个选择器共享预算。timeout 仍只控制本次 MCP
等待，上限 30 秒，等待超时不取消后台执行。

历史只保留当前会话最近 20 次记录，不持有旧 Worker/JVM。完整 failed_selectors
独立于最多 8 条展示堆栈。参数化／动态失败重跑所属方法；容器或无法精确
选择的方法扩大到所属类，通过 rerun_expanded_selectors 说明。重跑继承项目、
构建系统和 JDK，重新检查当前源码，产生新 ID，以 rerun_of 关联原记录。
无失败、任务未结束、记录淘汰、编译或基础设施错误均不自动重跑全部测试。
摘要保留不延长日志寿命，已清理的日志会明确标为不可用。

## 增量日志和等待

以下调用使用 java_status：

~~~json
{"action":"logs","source":"application","tail":50}
{"action":"logs","source":"application","cursor":"<next_cursor>","tail":50}
{"action":"wait","test_run_id":"test_original","timeout":30}
{"action":"wait","attempt_id":"launch_original","timeout":30}
{"action":"wait","reload_id":"reload_original","timeout":30}
~~~

等待三种 ID 必须且只能提供一个；timeout 默认 30，范围 0～30 秒。
task_pending 表明原任务是否仍在运行。等待释放 MCP 控制锁，其他调用可以
查询或取消任务；取消等待本身不取消任务。任务失效时明确报错，不提交替代任务。

省略 cursor 保留 tail 行为。游标绑定会话、来源和文件身份，不能指定任意路径；
截断、覆盖、替换／重启通过 cursor_reset_reason 说明。多字节字符未收齐时
保留到下一次读取，长行允许分段，结合 partial_line 和 has_more 继续读取。
输出上限不变，构建日志继续脱敏；无法完整脱敏的分段行显示占位符。
游标有界保留，失效后重新请求 tail。

## Processor 外部输入

每个模块在自己的 .jolink.json 声明：

~~~json
{"processor_inputs":{"main":["config/processor.json","templates"],"test":["src/test/processor-inputs"]}}
~~~

相对路径基于模块目录，也允许绝对路径。目录递归跟踪普通文件，配置及输入
新增、删除、修改进入现有 CompileSession 索引。无变化时比较元数据，
变化后才读取内容；变化重建对应 scope，清理并重新执行 APT。依赖传播由 JDT
完成，Fast Test、launch、restart 共用实现。

Maven／Gradle 的实际生成目录映射到 Worker 私有生成目录，新增源码按原生位置
解析 Lombok 配置及 import，不把生成文件写回用户目录。模型缓存按版本升级，
不清空全部缓存。未声明的任意 Processor I/O、Eclipse Filer SOURCE_PATH 和
混合语言编译不属于本次范围。

## HTTP 就绪检查

以下调用使用 java_application：

~~~json
{"action":"launch","project_path":"/project","main_class":"example.Main","ready_http":{"url":"http://127.0.0.1:8080/health","expected_status":200}}
{"action":"restart","ready_http":null}
~~~

固定 GET，默认期望 200，沿用 http://127.0.0.1 本机边界，不跟随重定向，
不提供鉴权或响应体规则。ready_port 必须与 URL 端口一致。后台请求间隔
至少一秒，单次超时两秒，status 不重复发请求。非预期状态保持 starting，
进程退出为失败。通过后停止检查，不作为持续健康监控。等待超时不终止应用。
restart 继承配置，显式 null 清除 HTTP 并保留原 TCP 端口。
HTTP／TCP 启动耗时分别记录，健康接口通过不等同于业务验收。

## 条件断点和单步

以下调用使用 java_debugger：

~~~json
{"action":"breakpoint","class_pattern":"example.Service","line":42,"condition":"count > 2","hit_count":3}
{"action":"step","suspension_id":"susp_current","step_mode":"into","step_excludes":[],"timeout":10}
~~~

计数每次 wait_event 重置；跳过前 N−1 次，其后每次检查条件。条件在事件线程
顶层帧求值，必须返回 boolean。false 恢复线程并继续原等待预算；
编译错误、非 boolean、目标异常保留暂停并返回诊断。方法调用可能改变状态；
结果未知沿用 evaluate 的恢复机制，不能自动重试。

step_mode 为 into、over（默认）、out。必须提供有效的事件线程 suspension ID，
只单步该线程，按行运行，默认没有排除规则。沿用 wait_mode、wait_handle 和
暂停生命周期；新命中产生新 ID，旧 ID 失效。取消、结束、退出和 detach 清理请求。
协议依据：[JDWP StepSize／StepDepth](https://docs.oracle.com/en/java/javase/17/docs/specs/jdwp/jdwp-protocol.html#JDWP_StepSize)。

## 未加载类和性能

受管项目直接使用 JDT 输出且由标准应用类加载器加载时，在短暂暂停 JVM 的
同一临界区完成最终分类和重定义，再配对恢复。已加载类走 HotSwap，未加载类
保留磁盘产物等待正常加载，不主动初始化。返回 redefined_classes 和 deferred_classes；
仅未加载类变化使用 apply_method=deferred_load，不能据此宣称 HotSwap 或业务验收通过。
外部 attach、JAR、自定义／歧义加载器、资源／删除、JVM 拒绝等沿用已有路径，
未知结果不自动重发。hotswap=false 和无变化 restart 的语义保持不变。

暖路径使用共享目录遍历采集元数据，减少源码 resolve/stat 和资源重复 stat，
不增加监听器、跨会话 Worker 或第二套缓存。可复现脚本：
scripts/measure_enhancement_paths.py。比较同机 Maven／Gradle 单／多模块，
每例 300 个额外源码、300 个资源，分别记录 Fast Test、启动、无变化 restart、
单文件增量的耗时和 Python 文件读取／复制调用次数。计数不等于物理磁盘 I/O。
