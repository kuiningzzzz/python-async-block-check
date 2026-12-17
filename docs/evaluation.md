# AsyncBlockCheck 实验与复核

2026-12-17 在 Windows 11、CPython 3.12.10 上复测 AsyncBlockCheck 1.2.0，Z3 Python 绑定 4.13.4.0、Ruff 0.12.2、Starlette 0.46.2、AnyIO 4.16.0。使用 [锁文件](../uv.lock) 与 [复现脚本](../benchmarks/run.py)，执行 `uv run --frozen python benchmarks/run.py`。以下数据来自 [本次汇总](results/summary.json)，计时随机器和系统负载变化。

另在 WSL2 Ubuntu、CPython 3.12.3 的临时目录安装 1.2.0 wheel，并用锁文件中的 SHA-256 校验依赖包。Windows 和 Ubuntu 各通过 112 个测试。两个环境复跑的标注集分类指标、验证状态计数和可信回放结果一致。SARIF 示例通过 OASIS 2.1.0 JSON Schema 校验，未测试外部平台上传。

## 1. 标注集与基线

[38 个标注样例](../benchmarks/manifest.toml) 含 23 个正例入口、15 个反例入口，共 24 个真实阻塞位置。判断标准是存在满足该例输入范围的执行前缀，能在事件循环线程抵达目标调用。网络、文件系统和进程操作均未真正执行。按样例及调用行去重，入口级按样例去重。4 例静态覆盖不完整，均计入下表。具体计分方法见 [实验说明](../benchmarks/README.md)，逐例结果见 [cases.json](results/cases.json)。

| 方法 | 位置 TP / FP / FN | 位置 P / R | 入口 TP / FP / FN | 入口 P / R |
| --- | --- | --- | --- | --- |
| 仅入口内直接匹配 | 13 / 6 / 11 | 68.42% / 54.17% | 13 / 6 / 10 | 68.42% / 56.52% |
| 所有线程观察都计为告警 | 23 / 6 / 1 | 79.31% / 95.83% | 22 / 6 / 1 | 78.57% / 95.65% |
| 完整静态扫描 | 23 / 3 / 1 | 88.46% / 95.83% | 22 / 3 / 1 | 88.00% / 95.65% |
| 静态扫描并验证 | 23 / 3 / 1 | 88.46% / 95.83% | 22 / 3 / 1 | 88.00% / 95.65% |
| 仅统计生成见证的子集 | 20 / 0 / 4 | 100% / 83.33% | 19 / 0 / 4 | 100% / 82.61% |

**独立外部基线。** Ruff 的 ASYNC210、220、221、222、230、251 在同一批片段上，位置 TP / FP / FN 为 15 / 6 / 9，P / R 为 71.43% / 62.50%。入口为 15 / 6 / 8，P / R 为 71.43% / 65.22%。Ruff 会独立检查未被指定入口等待的异步函数，例如 `coroutine`。其 API 覆盖和入口假设与本项目不同，结果只反映这批样例的表现。

**增益与误差。** 完整分析比入口直接匹配多命中 10 个真实位置，其中包括双层调用、跨函数回调和被等待的协程。线程分类消除了 `thread`、`executor` 和 `scheduled_worker` 三个误报。三个剩余误报分别来自跨过程条件矛盾、共享列表写入和越界后语句。静态域在这些位置保守合并。唯一漏报为 `unknown`，其目标由 getattr 动态构造，扫描留下未解析调用缺口。另三个部分覆盖样例为 `known_unknown`、`with`、`eager`，已知候选仍然保留。

## 2. 路径验证与回放

26 条静态诊断中，20 条有模型，3 条为 checked_paths_unsat，3 条为 inconclusive。三条无见证且完成检查的候选共检查 5 条终结路径，包括走向其他出口或发生越界的路径。此数按候选累加，不能解释为删除了 5 条诊断。三条不确定分别受限于字符串列表实参、任务调度和调用深度上限。验证不会改变扫描退出码。

对 38 例逐例预热，取各模式五次耗时中位数后求和。静态为 37.18 ms，开启验证为 99.87 ms，增加 62.69 ms。样例短小，不能据此推算大型服务耗时。1.2 保留相同的标注集，分类指标与 1.0 相同。新增路径和调度模型另由 [应用场景回归测试](../tests/unit/test_application.py) 检查，不将单元测试混入准确率统计。

[可信回放](../tests/replay/test_probe.py) 实测 1 / 1 通过。唯一白名单夹具 [trusted.py](../tests/fixtures/trusted.py) 在入口传入模型值 `n=3`，执行 `wait(n-1)`，探针在第 6 行收到 `(2,)`。检查了源文件、行号、实参及线程标识，线程与事件循环相同。报告列号 9 来自静态坐标。其余模型未做动态回放。

## 3. Starlette 人工复核

扫描 PyPI 分发版本 Starlette 0.46.2 的包目录，以该目录为源码根，默认推断无装饰器的顶层异步函数。共索引 34 个 Python 文件，选择 6 个入口，耗时 200.952 ms，0 条 AB001。共 15 条覆盖记录，其中 unsupported_syntax 11 条、unresolved_call 3 条、unsupported_model_call 1 条。一次操作可能引发多条记录。见 [扫描原文](results/starlette.json)。

| 入口 | 源码复核 | 覆盖 |
| --- | --- | --- |
| requests:empty_receive、requests:empty_send | requests.py 第 190、194 行定义的占位协程，直接抛出 RuntimeError | 模型内完整 |
| middleware.gzip:unattached_send | middleware/gzip.py 第 140 行定义，直接抛出 RuntimeError | 模型内完整 |
| concurrency:run_until_first_complete | concurrency.py 第 19 行起，发出弃用提示，在 AnyIO 任务组启动回调。可变参数、异步上下文管理和闭包超出模型 | 部分 |
| concurrency:run_in_threadpool | 第 35 行起，用 functools.partial 包装回调，再等待 anyio.to_thread.run_sync。缺少该库的调度模型，无法据此给出卸载证明 | 部分 |
| concurrency:iterate_in_threadpool | 第 54 行起，异步生成器通过线程池取迭代器元素。生成器协议未建模 | 部分 |

这次复核没有确认新缺陷。类方法、任意 ASGI 应用回调以及第三方库内部均未得到全面分析。缺少全项目真值，不计算 Starlette 的召回率。

## 4. AnyIO 稳定性复测

AnyIO 4.16.0 的包目录含 46 个 Python 文件。复查时曾在协程载荷合并处触发 TypeError。位置参数槽位为整数，关键字参数名为字符串，对混合键进行排序会失败。1.1 改用保持插入顺序的字典并集。复测分析了 52 个推断入口、116 个函数上下文，耗时 375.039 ms，0 条 AB001。

**52 个入口均为部分覆盖。** 其中生成器、动态后端加载和未解析的第三方调用尤其常见。按入口和源码位置统计，出现 788 条 unsupported_syntax、216 条 unresolved_call、39 条 unsupported_model_call 和 1 条全局 decorated_entry。同一库函数可被多个入口触达，记录数不能解释为独立问题数。这项实验验证了工具能完成扫描，不能推断 AnyIO 的阻塞缺陷数量。完整报告由脚本生成至 `benchmarks/output/anyio.json`。

## 5. 答辩演示顺序

1. 打开 [原始扫描](results/before.json)，从 app:fetch 走到 app:load，再定位第 6 行 time.sleep。
2. 对照 [正确卸载](results/compare-fixed.json) 中的 offload 边和 WORKER 观察。再看 [提前求值](results/compare-eager.json)，load() 先在 LOOP 执行，故为 persistent。最后看 [动态隐藏](results/compare-dynamic.json)，覆盖丢失使结果为 inconclusive。
3. 展示 [验证结果](results/verification.json)。possible 的本次模型是 n=1，impossible 需要 n 同时大于零且小于等于零。shared 经别名写入后条件为假，shared_possible 取 flag=True 时抵达目标。
4. 执行 `uv run --frozen python tests/replay/test_probe.py`，展示可检查的命中证据。最后用 Starlette 的部分覆盖说明分析边界。
