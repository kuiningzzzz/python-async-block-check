# AsyncBlockCheck

《软件分析技术》课程大作业。工具从 Python 异步入口追踪同步函数、回调和协程，报告事件循环线程上的潜在阻塞 API（AB001）。可以用 Z3 生成触发输入，也可以独立对照修改前后的扫描 JSON。

[开发规格](docs/python-async-blocking-design.md) · [实测与答辩演示](docs/evaluation.md) · [复现实验](benchmarks/README.md) · [报告样例](docs/results/)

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
asyncblockcheck scan TARGET [--src-root DIR] [--entry MODULE:FUNCTION ...]
    [--rules FILE] [--verify [--contracts FILE]] [--format text|json]
    [--output FILE|-] [--require-complete]
    [--static-timeout-ms N] [--verify-timeout-ms N]
asyncblockcheck compare BEFORE.json AFTER.json
    [--format text|json] [--output FILE|-] [--require-complete]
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
