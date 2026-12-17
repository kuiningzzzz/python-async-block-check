# AsyncBlockCheck

《软件分析技术》课程大作业。工具从 Python 异步入口追踪同步函数、回调和协程，报告事件循环线程上的潜在阻塞 API（AB001）。可以用 Z3 生成触发输入，也可以独立对照修改前后的扫描 JSON。

[开发规格](docs/python-async-blocking-design.md) · [实测与答辩演示](docs/evaluation.md) · [复现实验](benchmarks/README.md) · [报告样例](docs/results/)

## 1.2 版的实际使用建议

适合在 Python 3.12 项目中做本地排查、代码评审和 CI 提醒。建议先从入口清楚的 asyncio 服务开始，人工复核调用链并检查覆盖缺口。**零告警不能证明事件循环不会阻塞**。以框架回调、类方法、生成器为主的服务尤其需要结合运行时监控。真实包复核和已知局限见 [实验报告](docs/evaluation.md)。

可以直接试用 [带路由装饰器的接口](examples/service/handlers.py)。无需安装示例中的 webapp，也不会读取示例业务文件。

```sh
uv run --frozen asyncblockcheck scan examples/service --entry handlers:snapshot
uv run --frozen asyncblockcheck scan examples/service --include-decorated --format sarif --output service.sarif
```

第一条命令可看到 `asyncio.gather` 提交的 `read_config` 在 LOOP 读取文本，而 `read_cache` 在线程中读取字节。第二条会同时分析原始异步函数和装饰器下的函数体，同一行可能对应多个入口。两次均预期返回 1。

常用分析能力包括以下几项。

- 支持 `asyncio.gather`、`ensure_future`、`shield`、已识别循环的 `create_task` 以及固定字面量展开。只跟踪可达提交与结果摘要，不枚举任务顺序、异常竞争或取消。并发前缀的符号验证仍可返回 inconclusive。
- 从 `pathlib.Path` 构造、别名、路径拼接和 `joinpath` 跟踪到 open、read_text、read_bytes、write_text、write_bytes。仅有同名方法或类型注解不足以匹配。
- 追踪字典、元组、集合、格式化字符串中的求值，以及赋值表达式、断言和列表元素增量赋值。对 try 的各异常区域做保守探索，异常传播与 finally 的精确顺序未建模。这些近似操作会保留覆盖提示，不能据此生成完整路径见证。

### 接入 CI

在待测项目根目录执行 `asyncblockcheck scan src --format sarif --output scan.sarif`，将 src 换成实际源码目录。输出包含 [SARIF 样例](docs/results/service.sarif) 所示的调用链、位置和覆盖通知。文件使用 [OASIS 2.1.0 格式](https://docs.oasis-open.org/sarif/sarif/v2.1.0/os/schemas/sarif-schema-2.1.0.json)。源码根位于当前目录内时，路径包含相对于当前目录的前缀。工具只生成文件，不上传报告。保留原生 JSON 供 compare 使用。

- 初期把 1 当作需复核的发现，2 当作脚本或输入失败。先检查 partial 的原因，再决定是否对指定入口启用 `--require-complete`。装饰器的实际行为未经验证，启用装饰器扫描后也会保留相应缺口。
- 要单独拦截新增风险，可用同一工具版本、规则和显式入口扫描两个版本，执行 `asyncblockcheck compare before.json after.json --require-complete`。该模式在证据不足时也会以 2 退出，务必保留报告。1.1 修改了分析模型与策略摘要，请重新扫描旧基线。
- 报告文件先写入同目录临时文件，再一次替换。禁止将输入文件、Python 源码或符号链接作为输出。仅扫描受控规模的源码，时间上限按文件与分析步骤检查，不提供进程级资源隔离。

### FastAPI、Starlette 和 AnyIO

```sh
uv run --frozen asyncblockcheck scan examples/framework --frameworks --entry app:items
```

`--frameworks` 按静态导入识别 FastAPI / APIRouter 装饰器、Starlette Route 和 add_route 注册，JSON 的 routes 列出路由声明位置、方法与原始路径。异步端点及异步依赖走 LOOP，同步 HTTP 端点及同步依赖走 WORKER。普通直接调用仍继承调用方线程。参见 [FastAPI 调度说明](https://fastapi.tiangolo.com/async/)。支持默认值和 Annotated 中的 Depends，以及静态可解析的嵌套依赖及返回值。Starlette / FastAPI 的 run_in_threadpool 和 AnyIO 的 to_thread.run_sync 按延迟卸载处理。

默认仍会推断其他异步函数，可用显式入口聚焦某条路由。该模式不启动服务，不推断路由挂载前缀、请求合法性或依赖覆盖，动态和生成器依赖会留缺口。涉及依赖注入的验证返回 inconclusive。模型开关须在对照两侧保持一致。

### 按 Git 变更筛选入口

```sh
uv run --frozen asyncblockcheck scan examples/framework --frameworks --since HEAD
```

`--since REF` 将 Git 提交与当前工作树比较，包括暂存区与未暂存的最终变化，以及未忽略的新增文件。基准可以用 HEAD、提交哈希或分支。脚本不切换分支。仍会索引源码根，但只对受影响入口建摘要和执行验证。基于函数和方法的 AST 比较，沿导入、静态重导出、函数值与调用关系反向传播。同名方法可能多选。没有变化时入口列表为空，求解上下文数为零。

结构变化、增删文件、构造器变化或配置无法核实时会回退全量。JSON 的 incremental 显示基准提交、变更文件与函数、跳过的入口和回退原因。这是受影响入口报告，不含未重算入口的历史告警。compare 仅接受两次全量扫描。动态分派、忽略文件和运行时修改可能影响依赖推断，发布前应另做全量扫描。

### 分析项目类与实例

默认跟踪已选入口实际调用的项目类、构造器、实例字段、绑定回调、普通方法、静态方法和类方法。使用 `--include-methods` 可额外推断顶层类中的异步方法入口，也可直接指定 `--entry app:Service.fetch`。输入约定省略隐式 self 或 cls。独立分析方法时，不把构造器调用计入入口路径。静态分析可借助项目类型注解和简单构造器赋值推断字段；验证器仅信任路径上实际写入的实例字段。

静态字段按分配点合并，支持简单单继承。多重继承、描述符、动态替换和定制构造协议可能留下缺口或误报。新旧分析模型的策略摘要不同，对照前请用同一版本重新扫描基线。

### 离线交互报告

```sh
uv run --frozen asyncblockcheck scan examples/framework --frameworks --entry app:items --format html --output calls.html
uv run --frozen asyncblockcheck scan examples/demo.py --verify --contracts examples/contracts.toml --format html --output verification.html
uv run --frozen asyncblockcheck compare docs/results/before.json docs/results/fixed.json --format html --output changes.html
```

前两条命令检测到风险会返回 1，报告仍会生成。用浏览器打开单文件即可离线操作。可直接查看存档的 [框架调用图](docs/results/calls.html)、[见证路径](docs/results/verification.html) 和 [修复对照](docs/results/changes.html)。

- 在告警、线程观察和覆盖缺口中按入口、分类或关键词过滤。选择告警可查看静态链，有见证时可展开实际验证步骤。
- 调用图按入口展开求解器发现的执行边。点击节点可收起或展开分支，↺ 标出递归。图中合并了同名函数在同一线程上下文的调用点，不能将任意图路径视作具体运行证据。
- 对照页保留基线和修改版的观察，可并排查看 LOOP 与 WORKER 的变化。分享前留意报告含有源码路径、路由及见证输入。保留 JSON 基线用于后续对照。

## 安装和自检

支持 Python 3.12，以下命令在仓库根目录执行，适用于 PowerShell 和 Linux shell。使用 uv（本次实测 0.7.8），无需激活虚拟环境。首次安装需要取得锁定依赖。扫描期间只读取本地源码，不导入目标项目，也无需安装目标项目依赖、Java、Docker 或系统 Z3。

```sh
uv python install 3.12
uv sync --locked --python 3.12
uv run --frozen asyncblockcheck --help
uv run --frozen pytest -q
uv run --frozen ruff check src tests benchmarks
```

只安装分析器可用 `uv sync --locked --no-dev`，也可在已有的 Python 3.12 虚拟环境执行 `python -m pip install .`。安装后可以直接使用 `asyncblockcheck` 或 `python -m asyncblockcheck`。测试和实验需要完整开发依赖。

## 五分钟演示

先扫描存在阻塞的版本，再对照三种改动。以下命令逐条执行。**发现告警时 scan 正常返回 1**，启用 shell 的遇错退出选项时请单独处理这个返回值。

```sh
uv run --frozen asyncblockcheck scan examples/before
uv run --frozen asyncblockcheck scan examples/before --format json --output before.json
uv run --frozen asyncblockcheck scan examples/fixed --format json --output fixed.json
uv run --frozen asyncblockcheck compare before.json fixed.json --format json --output changes.json
uv run --frozen asyncblockcheck scan examples/eager --format json --output eager.json
uv run --frozen asyncblockcheck compare before.json eager.json
uv run --frozen asyncblockcheck scan examples/dynamic --format json --output dynamic.json
uv run --frozen asyncblockcheck compare before.json dynamic.json
```

| `app:fetch` 中的改动 | 对照结果 | 证据 |
| --- | --- | --- |
| `await asyncio.to_thread(load)` | [offload_observed](docs/results/compare-fixed.json) | 同一调用点在 WORKER，路径包含卸载边 |
| `await asyncio.to_thread(load())` | [persistent](docs/results/compare-eager.json) | 求值实参时已经调用 load |
| `globals()['load']()` | [inconclusive](docs/results/compare-dynamic.json) | 动态目标未解析，无法确认变化 |

再验证跨过程条件和共享列表。输入约定见 [contracts.toml](examples/contracts.toml)，源码见 [demo.py](examples/demo.py)。

```sh
uv run --frozen asyncblockcheck scan examples/demo.py --verify --contracts examples/contracts.toml
uv run --frozen asyncblockcheck scan examples/demo.py --entry demo:possible --entry demo:impossible --verify --contracts examples/contracts.toml --format json --output witness.json
uv run --frozen python tests/replay/test_probe.py
uv run --frozen python benchmarks/run.py
```

`possible` 的初始输入可以为 1 或 2，`impossible` 的已检查路径无解。列表例中，辅助函数经别名把首元素改为 False，只有检查取反条件的 `shared_possible` 能产生见证。最后两条命令分别执行白名单夹具回放和完整实验。后者同时生成上述扫描和对照示例，文件位于 `benchmarks/output/`。

## CLI 与结果判读

```text
asyncblockcheck scan TARGET [--src-root DIR] [--entry MODULE:FUNCTION ... | --include-decorated]
    [--include-methods] [--frameworks] [--since REF]
    [--rules FILE] [--verify [--contracts FILE]] [--format text|json|sarif|html]
    [--output FILE|-] [--require-complete]
    [--static-timeout-ms N] [--verify-timeout-ms N]
asyncblockcheck compare BEFORE.json AFTER.json
    [--format text|json|html] [--output FILE|-] [--require-complete]
```

- 目标可以是单文件或目录。默认源码根为文件父目录或目标目录，普通包建议把根设为包的上一级。例如 `scan src/app/handlers.py --src-root src --entry app.handlers:fetch`。索引可覆盖整个根。省略入口时，仅在目标范围内推断无装饰器的顶层异步函数。显式普通函数以 SYNC 开始，`asyncio.run` 可进入 LOOP。
- [内置规则](src/asyncblockcheck/rules.toml) 覆盖休眠、打开文件、同步 HTTP 和子进程调用。用 `--rules examples/rules.toml` 增加带限定名的阻塞 API 和回调边界。eager 立即提交，deferred 在等待或调度时提交。标注 user_contract 的证据依赖用户声明。
- 输入类型支持 int、bool、int_list、bool_list。整数需 min 和 max，列表需 length（0 至 16），初始列表参数各自独立。有参入口无约定时仍可扫描，验证为 inconclusive。无参入口可直接使用 `--verify`。
- 默认文本输出，`--format json` 输出 UTF-8 单对象。diagnostics 只含 LOOP 候选，observations 也包含 WORKER 和 SYNC。trace 为最短静态执行链，witness_trace 为实际求解的前缀。model_witness 只说明模型内能抵达调用；checked_paths_unsat 只覆盖已检查路径；inconclusive 表示缺少约定、未知语义或预算不足。三者均保留静态告警。
- 两次扫描必须使用相同入口列表、入口模式和策略摘要。锚点忽略行号变化，同一锚点对应多个位置会标为 ambiguous。仅告警消失且没有线程证据时，完整覆盖下为 no_longer_reported。覆盖缺口请查 coverage_gaps，线程变化不能证明实际性能改善。
- 退出码 2 表示输入或输出错误，或 `--require-complete` 遇到部分覆盖。后者仍写出报告。退出码 1 表示存在 AB001 或对照发现 introduced。其余为 0。静态与验证总超时默认各 30000 ms，实际生效的预算写入 limits。

## 实现与课程对应

| 课程技术 | 主要实现 |
| --- | --- |
| A1 控制流与数据流 | [前端](src/asyncblockcheck/frontend.py)、[CFG 转换](src/asyncblockcheck/lower.py)、[活跃临时变量](src/asyncblockcheck/ir.py) |
| A2 过程间传播、A3–A4 指向集合及调用点上下文 | [有限值域](src/asyncblockcheck/domain.py)、[工作队列与返回依赖](src/asyncblockcheck/solver.py) |
| A5 组合分析 | 函数值与线程上下文共同决定执行边，延迟对象以稳定身份引用载荷，载荷增长后重新调度消费者 |
| B1 路径约束、B2 共享列表 | [有界执行器](src/asyncblockcheck/verify/engine.py) 在同一 CFG 上独立保存各分支的栈、堆和原始符号 |
| 证据与复核 | [报告](src/asyncblockcheck/report.py)、[对照](src/asyncblockcheck/compare.py)、[回放](tests/replay/test_probe.py) |

默认最多索引 1000 个文件，每入口 1024 个上下文，每值 64 个精确候选。验证每候选至多 4 层被调帧、每回边 2 次、32 条终结路径、2000 步和 2 秒，单次 SMT 查询至多 200 ms。静态扫描会合并路径与列表元素，可能误报。动态导入、反射、复杂装饰器、类分派、一般异常处理、生成器和任意第三方调度协议等超出模型，可能漏报。验证不模拟真实 I/O 或并发交错。普通命令不会执行回放，只有测试和实验脚本运行仓库内固定夹具。
