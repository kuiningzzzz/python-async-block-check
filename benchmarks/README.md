# 复现实验

在仓库根目录使用 Python 3.12 和 uv。

```sh
uv sync --locked --python 3.12
uv run --frozen python benchmarks/run.py
```

脚本读取 [manifest.toml](manifest.toml)。每个样例单独放入临时目录的 `case.py`，首行为统一导入，后面原样写入 `source`。人工标签 `hits` 用片段内一基行号，空数组代表无真实命中。全部样例显式选择 `case:main`，有参数的样例令 `n` 为 −5 到 5 的整数。标签只参与事后计分。每个样例的同一行最多一个目标 API，故该集合中按行计分与按调用点计分等价。

计算位置集合和入口集合与标注的交、差，得到 TP、FP、FN。precision = TP / (TP + FP)，recall = TP / (TP + FN)。所有缺口样例参与分母。每例预热一次，交替运行静态和验证模式各五次，分别取中位数再求和。计时范围为库函数报告内的分析耗时，包含索引和约定读取，排除解释器启动、输出、Ruff 和回放。

- `direct` 用同一内置规则集合对入口 AST 做直接匹配，展开显式 from 导入别名，不跟踪局部变量、控制流或其他函数。
- `context_blind` 把同一求解器的所有上下文观察计为告警，用于隔离线程分类的作用。
- `static` 和 `verified` 都按 AB001 计分，`witness` 单独呈现有模型的子集。
- 外部基线由锁定的 Ruff 0.12.2 单独扫描整个临时样例树。脚本从 JSON 的文件路径和行号归入各例。等价命令如下。

```sh
ruff check --isolated --no-cache --select ASYNC210,ASYNC220,ASYNC221,ASYNC222,ASYNC230,ASYNC251 --output-format json CASE_DIRECTORY
```

每次运行生成 `benchmarks/output/`，不覆盖 [存档结果](../docs/results/)。

| 文件 | 内容 |
| --- | --- |
| cases.json、summary.json | 逐例标签、命中、覆盖缺口、计时、汇总指标与探针证据 |
| starlette.json | 从安装元数据定位 Starlette 0.46.2 的源码目录，用默认入口规则扫描 |
| anyio.json | 扫描锁定的 AnyIO 分发包，回归检查多次传播混合实参时的稳定性。存档只保留 summary.json 中的统计，完整报告可由脚本重建 |
| before、fixed、eager、dynamic 的 JSON | 四次正式 CLI 扫描 |
| compare-*.json | 正确卸载、提前求值和动态调用三种对照 |
| verification.json | 两组跨函数与列表对照的见证和路径 |

复核方法和本次实测见 [实验报告](../docs/evaluation.md)。Starlette 和 AnyIO 仅作源码输入。回放脚本固定使用仓库的 trusted.py，不能传入自定义项目路径。
