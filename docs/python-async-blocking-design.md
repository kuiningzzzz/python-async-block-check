# AsyncBlockCheck：Python 异步阻塞调用检测器开发规格

**仓库名：`async-block-check`。** 本文定义最终产品的需求、接口、算法和验收标准。静态扫描、路径验证、报告对照、自动测试和实验复现为同一成品的交付内容。`--verify` 在运行扫描时开启路径验证。文中的命令和输出用于规定实现和验收。

## 1. 产品用途与行为

工具扫描 Python 源码，发现异步入口通过普通函数、辅助模块和回调等调用路径，在事件循环线程执行可能阻塞的同步 API 的情况。它应当回答：

1. **在哪里阻塞？** 报告入口、阻塞 API、源码坐标和调用链。
2. **什么输入能触发？** 在显式输入约定和受支持的有界执行内生成见证，并说明不能验证的原因。
3. **修复后发生了什么变化？** 对照同一入口的两次分析，识别持续告警、新候选以及有线程卸载证据的变化。

核心规则 `AB001` 指“在当前模型下，某个入口存在一条抽象可达的事件循环执行链，可能调用已知的阻塞 API”。不判断真实 I/O 耗时、实际运行频率或整个程序安全。扫描、符号验证、对照三个功能均只读取文件，**不导入、执行或改写被分析项目**。动态回放只用于随项目交付、明确列入白名单的可信测试夹具。

~~~python
import asyncio
import time

def load():
    time.sleep(1)
    return 42

async def direct():
    return load()

async def offloaded():
    return await asyncio.to_thread(load)

async def eager_argument():
    return await asyncio.to_thread(load())
~~~

`direct`、`eager_argument` 必须在 `time.sleep` 处报警。`offloaded` 不报循环阻塞，并记录 `WORKER` 中的 API 调用观察。`load()` 出现在实参中时先在当前线程求值，后续可能因传入不可调用对象而失败，不影响此前抵达阻塞操作。[Python 求值顺序](https://docs.python.org/3.12/reference/expressions.html#evaluation-order)、[asyncio.to_thread](https://docs.python.org/3.12/library/asyncio-task.html#asyncio.to_thread)

## 2. 环境与分析边界

用 Python 3.12 实现并分析 Python 3.12 源码，支持 Windows PowerShell 与 Linux shell。`pyproject.toml` 注册 `asyncblockcheck` 命令；解析使用标准库 `ast`、`symtable`；求解使用 Python Z3 绑定 `z3-solver`。交付锁定的依赖和可复现的测试环境。运行不要求安装目标项目的依赖，不需要 Java、系统级 Z3 或 Docker，不联网读取目标库。[AST 文档](https://docs.python.org/3.12/library/ast.html)、[符号表文档](https://docs.python.org/3.12/library/symtable.html)

| 范围 | 成品必须支持 | 不纳入模型 |
|---|---|---|
| 模块 | 单文件、源码目录、普通包、静态导入、别名导入、相对导入、可解析的静态重新导出 | 动态/通配导入、命名空间包与模块初始化副作用 |
| 函数 | 顶层 `def/async def`、局部别名、函数值传参及返回、字面量默认参数、递归 | 闭包、复杂装饰器行为、类分派、反射、模块/库绑定的运行时改写 |
| 实参 | 普通参数、仅位置参数、仅关键字参数、显式位置和关键字传参 | `*args/**kwargs` 的接受与展开、动态默认值 |
| 控制流 | 赋值、表达式、`if/else`、`while`、`for … in range(…)`、`break`/`continue`、`return`、普通 `raise`、`pass`、布尔短路 | 循环 `else`、一般迭代器、完整异常处理、`with/async with` 协议体、`match`、推导式、生成器 |
| 异步 | 已知协程、`await`、`create_task`、`sleep`、`to_thread`、`asyncio.run`、`get_running_loop`、默认 `run_in_executor` | 任务取消、任务交错求解、`gather`、`TaskGroup`、任意异步框架或自定义执行器 |
| 符号值 | 布尔、整数线性运算、受限的同质定长列表和别名 | 浮点、整除、取模、非线性乘法、动态类型运算、任意库效果及真实文件系统 |
| 工具交付 | 本地 CLI、解释路径和见证、报告对照、回放与评估 | 自动改代码、IDE 插件、通用死锁/性能分析、真实项目自动执行 |

不支持的**可达**操作要留下覆盖说明，不能将它当作安全代码。能用未知值保守继续的就继续，否则停止受影响的路径并标为部分覆盖。例如对 `with open(...) as f` 仍须分析第一个上下文表达式的调用，然后报告未建模的协议及主体；不将主体无条件遍历。不相关未调用函数的语法仅在被选为入口或变为可达后影响相应入口；无法解析文件等全局错误单列。

## 3. 命令行与输入输出约定

~~~text
asyncblockcheck scan TARGET [--src-root DIR] [--entry MODULE:FUNCTION ...]
    [--rules FILE] [--verify --contracts FILE]
    [--format text|json] [--output FILE|-] [--require-complete]
    [--static-timeout-ms N] [--verify-timeout-ms N]

asyncblockcheck compare BEFORE.json AFTER.json
    [--format text|json] [--output FILE|-] [--require-complete]
~~~

- `TARGET` 为 `.py` 或目录。默认源码根为文件父目录或目标目录；显式根应包含目标。入口发现限于目标范围，导入索引可覆盖整个源码根。按相对路径枚举文件，不跟随符号链接，排除隐藏目录、`.git`、`.venv`、`venv`、`__pycache__`、`build`、`dist`。源码按 Python 编码声明读取。
- `--entry` 可重复，指定索引内的顶层函数。异步入口以 `LOOP` 分析，普通入口以 `SYNC` 分析。未指定时，从目标范围选取无装饰器的顶层 `async def`，报告 `entry_mode=inferred`；这是入口假设，不代表程序实际启动会经过它。跳过的装饰器入口记 `decorated_entry`；显式指定有装饰器的函数时只分析原始体并说明限制。入口不存在或最终没有入口为参数错误。
- `--rules` 加载第 7 节的额外规则。`--verify` 启用有界路径验证。`--contracts` 提供第 8 节的输入约定，只能与 `--verify` 一起使用。有形参的入口缺少输入约定时仍执行静态扫描，该入口的候选见证记为 `inconclusive`。约定格式或参数名非法时退出 2。两项超时均接受正整数，默认各 30 000 毫秒。
- 默认以 `text` 格式写入标准输出。`--output -` 等价于标准输出。JSON 模式的报告流仅含一个 UTF-8 JSON 对象，进度或错误写入标准错误。输入文件无法读取、输出无法写入或 JSON 报告不合法时退出 2。致命输入错误不生成分析报告，启用 `--require-complete` 遇到部分覆盖时仍输出已有报告，供调用方检查覆盖原因。
- 退出码按优先级处理：`2` 表示无效输入、参数、入口、规则或报告，或启用 `--require-complete` 时静态扫描/对照不完整；`1` 表示扫描发现 `AB001` 或对照发现 `introduced`；其余为 `0`。验证不确定不得消除扫描告警，也不改变静态覆盖状态。

~~~powershell
asyncblockcheck scan ./before/src --entry app.handlers:fetch --format json --output before.json
asyncblockcheck scan ./after/src --entry app.handlers:fetch --format json --output after.json
asyncblockcheck scan ./before/src --entry app.handlers:fetch --verify --contracts contracts.toml
asyncblockcheck compare before.json after.json --format json --output changes.json
~~~

## 4. 架构、前端与标识

独立仓库组织如下；无需把 Java Lab 编译链移入自选项目。文件可拆分，但下述职责及公共契约必须完整。

~~~text
async-block-check/
  pyproject.toml
  README.md
  src/asyncblockcheck/
    cli.py         # 参数、输出及退出码
    frontend.py    # 文件、符号表、模块与导入索引
    ir.py          # 节点身份、基本块、源码位置
    lower.py       # AST → CFG
    domain.py      # 抽象值与合并
    solver.py      # 上下文、摘要、静态工单
    models.py      # 阻塞 API 和异步边界
    rules.toml
    verify/        # 有界符号执行、路径堆和见证
    report.py      # 诊断、观察与证据
    compare.py     # 报告差异
  tests/{unit,fixtures,integration,replay}/
  benchmarks/{manifest.toml,README.md,run.py}
  docs/evaluation.md
~~~

~~~mermaid
flowchart LR
  A[Python 源码] --> B[作用域索引与 CFG]
  B --> C[跨过程静态扫描]
  M[API 模型和执行边界] --> C
  C --> D[候选告警与调用观察]
  B --> E[有界路径验证]
  D --> E
  D --> F[结构化报告]
  E --> F
  F --> G[修改前后对照]
~~~

**模块与作用域。** 从相对路径推导模块名，普通包用 `__init__.py` 确认；映射到同一模块的冲突记录歧义。模块内以源码顺序索引静态定义、导入、字面量和简单别名。先解析项目内绑定，避免把本地同名模块错当第三方库；外部名称按规则识别。局部 `open` 遮蔽内置函数时用真实绑定；`import time as t; wait=t.sleep` 返回 `time.sleep`；重绑后失效。未知对象上的 `obj.sleep()` 不按尾部方法名匹配。循环导入中无法析出的绑定为未知；运行时模块赋值和猴子补丁影响的名称记录缺口，不参与完整见证。

**控制流。** IR 具有 `Bind/ReadAttr/LoadItem/StoreItem/Call/Await/Branch/Jump/Return/Raise` 及基本块。保留求值顺序，短路拆分为控制流；`return/raise` 没有顺序后继。`break` 跳到循环出口，`continue` 去下轮检查；`range` 的开始和结束表达式按调用顺序求值，支持正负非零字面量步长，其他步长记录缺口。函数正常走到末尾返回 `None`。不执行目标项目来推导 CFG。

**位置。** 以模块、限定名及定义位置区分 `FunctionId`，以源码路径、节点种类及区间区分 `SiteId`。报告路径相对源码根、使用 `/`；行列一基、列为 Unicode 码点位置、结束区间排他。AST 的 UTF-8 字节偏移须转换，不能直接用作人读列号。[AST 源码坐标](https://docs.python.org/3.12/library/ast.html#ast.AST)

## 5. 静态分析实现

每个根入口独立分析，摘要键为 `(EntryId, FunctionId, ExecContext, IncomingSite)`。`IncomingSite` 只保留最近一次**实际执行**的静态调用点，根用哨兵；不把整个动态栈塞进摘要键。执行上下文分为 `LOOP`（事件循环线程）、`WORKER`（已识别的线程回调）、`SYNC`（普通同步入口）及 `UNKNOWN`。同一个函数在不同上下文分别求解。只有 `LOOP` 的已知阻塞观察产出 `AB001`；归属未知写入覆盖缺口，不能作为已卸载的证据。

### 5.1 值域与转移

- 每个基本块入口为局部绑定映射，基本块不可达是独立的底值。每个值保存有限候选：项目函数、已解析 API、模块、布尔/`None`/源码常量、普通标量、未知、未绑定、协程/线程请求/任务/循环引用。计算出的整数过宽时归并为普通数值；不因循环在域里添加无穷多常量。`Unknown` 可与已知目标共存。
- 局部赋值覆盖当前绑定；汇合按变量取并集，保留某一路径未绑定的事实。已知常量条件可剪枝，未知条件保留两边。静态阶段可保守汇总受支持列表中的标量，不用精确列表内容证明安全；精确列表写回由验证器处理。不建模容器中的函数 / 协程目标时记录缺口。
- 已知同步调用在当前上下文立即进入目标。把求值后的实参按签名绑定，合并到对应摘要入口。摘要至少保存正常返回可达性、返回值集合和反向调用依赖；返回增长重调度调用者。未发现返回事实不是未知正常返回。规范允许已知错误边终止，未知外部调用则保守给未知正常结果并留下缺口；两者不可混淆。
- 延迟对象身份为 `(创建者摘要键, 创建语句, 种类)`，目标与实参单独存入载荷表。对象只创建或返回不执行。消费引用的 `await`/调度点订阅载荷变化；合并新的可能实参要唤醒消费方。引用只保存稳定标识，不递归展开参数值树。

### 5.2 工单与预算

~~~text
初始化选定入口和工单。
依次解释上下文内的 CFG：
  可达节点按语义求值并解析候选调用。
  合并实参到目标入口；正常返回摘要增长时唤醒依赖调用点。
  延迟对象消费产生执行边；收集阻塞 API 的上下文观察。
  条件合并推进后继；未知操作留下覆盖缺口。
到达不动点或资源上限后，输出已发现的候选与证据。
~~~

函数级重算或块级增量均可；合并单调增长、工单可去重，遍历顺序稳定。默认静态预算为最多 1 000 个索引文件、每入口最多 1 024 个函数上下文、每个值集合最多 64 个精确候选、全局静态时间 30 秒。命中上限保留已发现的阻塞事实及已知候选，对遗漏部分记录具体预算缺口。未求完的摘要不可成为“安全”的证据。固定的有限域、静态调用点及摘要键保证不依赖递归展开来使静态分析结束。

## 6. 调度与线程边界：执行语义表

所有调用先求值调用目标及实参，再应用模型。当前线程的实参求值不会被外层异步函数包装所转移。

| 操作 | 必须实现的语义 |
|---|---|
| 普通 `f(x)` | 同上下文立即执行；在异步函数里调用同步 `def`，仍在 `LOOP` |
| 协程 `af(x)` | 先求实参，创建 `CoroRef`；这一步不执行协程函数体 |
| `await coro` | 已知协程在当前循环运行并等候结果；未知 awaitable 记录缺口 |
| `asyncio.create_task(coro)` | 在 `LOOP` 立即提交协程或线程请求并得到 `TaskRef`，即使调用方不等待也分析任务的可达执行。在已知无运行循环的 `SYNC`/`WORKER` 中调用时没有正常继续边 |
| `await task` | 等待已提交的任务返回，不再次激活原协程 |
| `asyncio.to_thread(f, x)` | 得到延迟线程请求；调用此 API 本身不会立刻执行 `f` |
| 等待或调度线程请求 | 以 `WORKER` 执行同步回调；若回调返回另一个协程对象，返回对象而不隐式等待它 |
| `await asyncio.sleep(…)` | 已建模的协作式等待，不匹配阻塞规则；实参调用仍按当前上下文求值 |
| `asyncio.run(coro)` | 在 `SYNC`/`WORKER` 启动一个 `LOOP` 并等待结果；已处于运行的 `LOOP` 时没有正常继续边 |
| `asyncio.get_running_loop()` | 已知 `LOOP` 中返回 `LoopRef`；已知非循环上下文没有正常返回 |
| `loop.run_in_executor(None, f, ...)` | 接收者已识别且默认执行器未重配置时立即提交 `WORKER` 回调，返回可等待引用；没有等待也仍然提交 |
| 执行器未知、自定义或被重配置 | 标出 `unknown_executor`；不能据此证明一次调用已卸载 |

表中省略号表示显式位置实参，不要求支持星号解包。自定义调度、取消、未知循环工厂不作精确语义断言。只创建后丢弃的协程不会在该调用链执行；自动入口模式独立分析其函数体时，报告应表明那是另一个入口假设。[协程和线程请求](https://docs.python.org/3.12/library/asyncio-task.html)、[默认执行器](https://docs.python.org/3.12/library/asyncio-eventloop.html#asyncio.loop.run_in_executor)、[asyncio.run](https://docs.python.org/3.12/library/asyncio-runner.html#asyncio.run)

## 7. API 规则和用户边界契约

内置 `AB001` 匹配 `time.sleep`、`builtins.open`、`io.open`、`urllib.request.urlopen`、`requests.get`、`requests.post`、`subprocess.run`，均按完全限定名识别，附消息、风险类别和简短建议。只匹配**已执行的调用点**，不因导入、创建函数字符串或传递函数对象产生告警。规则表达可能阻塞的操作，不计算具体等待时间。[Ruff 同步睡眠](https://docs.astral.sh/ruff/rules/blocking-sleep-in-async-function/)、[Ruff 阻塞文件打开](https://docs.astral.sh/ruff/rules/blocking-open-call-in-async-function/)、[Ruff 同步 HTTP](https://docs.astral.sh/ruff/rules/blocking-http-call-in-async-function/)

~~~toml
[[blocking]]
symbol = "my_sdk.load_snapshot"
message = "同步读取快照可能阻塞事件循环"
hint = "核对接口语义后考虑异步 API 或线程卸载"

[[worker_boundary]]
symbol = "project_pool.submit_io"
callback_arg = 0
dispatch = "eager"
~~~

配置是 UTF-8 TOML。顶层允许 `blocking`、`worker_boundary` 两个表数组，省略时视为空。`blocking` 的三个字段均为非空字符串，类别为用户定义阻塞操作。`symbol` 至少含两个以点分隔的 Python 标识符，两类规则共用这个符号命名空间。

`callback_arg` 是从零开始的非负整数。回调前的位置参数由包装器使用，回调后的位置实参与全部关键字转交给同步回调。`eager` 立即提交，返回可等待的任务引用；`deferred` 返回待消费的线程请求。回调位置缺失、形状错误或目标未知时记 `unsupported_model_call`。用户边界契约替代对该包装函数体的解释，报告标注 `user_contract`，证据依赖配置中的承诺。配置只作声明。缺字段、非法字段、重复定义、非限定名和与内置模型冲突均退出 2。

## 8. 有界符号验证与输入见证

扫描结束后，`--verify` 对已知 `(入口, 调用点, API, LOOP)` 候选进行有界验证。不能拿静态调用图中的一条路径直接拼条件；应在复用的 CFG 中从入口重新走一条截至目标点的执行前缀，求值实参、绑定形参、保存调用者、执行路径写入并检查约束。静态证据可以指导搜索顺序，但不能把不同路径的值拼成一条见证。

### 8.1 输入约定

~~~toml
[entry_contract."demo:possible".n]
type = "int"
min = -100
max = 100

[entry_contract."demo:list_entry".items]
type = "int_list"
length = 2
min = -10
max = 10
~~~

`type` 允许 `int/bool/int_list/bool_list`。整数及整数元素必须提供整数闭区间 `min/max`，且 `min <= max`。列表必须提供整数 `length`，范围为 0–16。只接受相应类型需要的字段。约定中的入口必须在源码索引内，同一入口的约定覆盖其全部形参，按名称匹配。默认值只用于程序内部的省略实参调用，入口验证为每个形参提供输入。无形参入口使用空约定，可直接验证。初始列表参数分别分配独立身份，报告标明“初始形参列表不互相别名”。函数内部通过赋值、传递和返回形成的别名必须保留。输入类型来自约定。

### 8.2 执行、共享状态与回放

- 每条路径维护指令位置、独立调用栈、局部绑定、路径公式、路径堆、初始入口符号、执行上下文和预算。整数按数学整数建模，布尔单独建模；支持赋值、线性算术和比较、短路、受支持 CFG 的有界循环。保留初始符号而不是在参数重绑后覆盖。遇到分支时互补约束分别进入独立环境。模型参考 [B1](b1.md) 的栈帧、路径约束和见证提取，以及 [Z3 有界检查](https://theory.stanford.edu/~nikolaj/programmingz3.html#sec-bounded-model-checking)。
- 验证受支持的同步辅助函数、直接等待已知协程及已知同步入口的 `asyncio.run`。不枚举并发任务调度、取消、线程间共享修改或真实 I/O；若这些行为或未知库返回可能影响候选前缀，记录未验证原因。禁止把未知结果凭空造为用户可控入口输入。
- 列表堆按路径内对象身份组织，存同质、定长元素。支持字面量创建、`len`、别名、元素读写、重绑、跨函数传参和返回。对下标 `i` 先正规化 `j = if i < 0 then i + len else i`，再约束 `0 <= j < len`；符号下标可用有限 ITE 或 SMT 数组表达选择和写入。各分支独立保存堆版本，引用重绑不修改旧列表。见证从原始列表符号读取，不用修改后的堆作为输入。[B2](b2.md)
- 验证终点是**正常前缀到达该 API 调用**，要求目标点、已解析 API 和 `LOOP` 一致，实参求值已完成。目标之前发生且未处理的异常不算抵达，目标之后抛出异常不影响已抵达的事实。因此不要求像 B2 那样让入口最终正常返回。见证不声称真实 I/O 成功或等待。
- 提供只面向仓库内可信夹具的回放测试。给夹具传入见证值，将阻塞函数替换为探针，检查调用位置、实参和线程。测试实际命中才可记录 `fixture_replay=confirmed`；普通报告不声称已对目标项目执行回放。

将下例保存为 `demo.py`，使用第 8.1 节的 `demo:possible` 输入约定。分析目标是在 `n > 0` 且 `n - 2 <= 0` 时调用 `time.sleep`。见证可取 `n=1` 或 `n=2`。把调用参数改成 `n` 后，两条约束矛盾。若还有别的路径能到达同一调用点，仍需继续查找见证。

~~~python
import time

def wait_on_nonpositive(x):
    if x <= 0:
        time.sleep(1)

async def possible(n):
    if n > 0:
        wait_on_nonpositive(n - 2)
~~~

~~~python
import time

def disable(options):
    options[0] = False

async def handler(flag: bool):
    options = [True]
    alias = options
    if flag:
        disable(alias)
    if flag and options[0]:
        time.sleep(1)
~~~

此例不能产生模型见证：`flag=True` 时写入同一个列表使 `options[0]` 为假，`flag=False` 时短路。将条件改成 `flag and not options[0]` 必须可生成 `flag=True`。若 `disable` 仅重绑其局部参数，调用者的列表不得跟着改变。

### 8.3 有界预算与结论

每路径最多 4 层被调帧（不含入口）、每条回边最多 2 次；每候选最多 32 条终结或截断路径、2 000 条解释步骤、2 秒；每次 SMT 检查最多 200 毫秒；总验证时间受 CLI 全局限制。以上均为本工具的工程限额，不引用 Lab 样例的完备性保证。按告警稳定顺序求解，超预算候选保留且有原因。

| `verification.status` | 语义 |
|---|---|
| `not_run` | 未启用验证 |
| `model_witness` | 一条受支持前缀有解，附初始输入、约定和对应路径 |
| `checked_paths_unsat` | 至少完成一条路径检查，已检查路径全无解，且未因未知语义、超时或预算截断；只报告检查过的路径，不作全局不可达声明 |
| `inconclusive` | 无见证且有未知、缺约定、没有可检查路径、超时或预算截断 |

验证只增加证据，任何状态都不自动删除 `AB001`。一条可行见证优先展示；还未检查的其他路径不妨碍报告这一见证。

## 9. 报告结构和解释

文本诊断为 `path:line:column: warning AB001: 消息`，后附入口、候选链、执行上下文、验证结果和建议。利用有来源的执行边从入口重建候选链；稳定地选择最短链并消除递归环。模型见证另展示该见证自身的路径，不能引用另一条未经核验的静态链。

JSON 固定包含以下顶层字段：

| 字段 | 契约 |
|---|---|
| `schema` | `asyncblockcheck.scan` |
| `status` | `complete_within_scope` 或 `partial`；任何可达覆盖缺口、未完成入口或全局解析缺口使扫描部分覆盖 |
| `entry_mode / entries / entry_status` | `explicit/inferred`、排序后的入口数组，以及每入口的静态覆盖状态映射 |
| `policy_digest` | 对内置和用户规则及异步边界规范化后计算的 SHA-256，包含语义配置，不含绝对路径 |
| `limits / stats` | 所有实际生效的预算；文件数、入口数、上下文数及实际毫秒耗时 |
| `diagnostics` | 所有去重后的 `AB001` |
| `observations` | `LOOP/WORKER/SYNC` 中已知阻塞 API 的观察，包含没有告警的工作线程观察 |
| `coverage_gaps` | 未解析调用、未建模语法、预算、解析或模型缺口的列表 |

固定位置对象：`{file, line, column, end_line, end_column}`。`diagnostics` 的每项包含 `rule, entry, context, api, anchor, location, message, trace, verification`；`observations` 则包含 `entry, context, api, anchor, location, trace`。每条告警应有对应 `LOOP` 观察。告警以 `(rule, entry, api, location)` 去重，观察以 `(entry, context, api, location)` 去重，按相对路径、坐标、入口、规则/上下文和 API 排序。`anchor` 是 `(rule, 相对路径, 所属函数限定名, api, 不含坐标的标准化 Call AST)` 序列的 SHA-256；它是不受行号移动影响的对照锚点，不保证跨重命名。相同调用表达式出现多次时位置仍不同。

`trace` 的每项包含 `kind, caller, callee, location, provenance`。调用/等待/调度/卸载/开循环分别用 `call/await/schedule/offload/run_loop`，来源为 `source/builtin_model/user_contract`。候选链不承诺是具体堆栈。`verification` 固定包含 `status, inputs, input_contract, checked_paths, reasons, witness_trace`：无见证时 `inputs=null`、`witness_trace=[]`；没有约定时 `input_contract=null`；有见证则 `inputs` 为初始参数名到 JSON 值的映射，`witness_trace` 必须含实际验证的前缀步骤，可额外使用 `branch_true/branch_false`（此时 `callee=null`）。例如：

~~~json
{
  "status": "model_witness",
  "inputs": {"n": 1},
  "input_contract": {"n": {"type": "int", "min": -100, "max": 100}},
  "checked_paths": 1,
  "reasons": [],
  "witness_trace": [
    {
      "kind": "branch_true", "caller": "demo:possible", "callee": null,
      "location": {"file": "demo.py", "line": 8, "column": 8, "end_line": 8, "end_column": 13},
      "provenance": "source"
    },
    {
      "kind": "call", "caller": "demo:possible", "callee": "demo:wait_on_nonpositive",
      "location": {"file": "demo.py", "line": 9, "column": 9, "end_line": 9, "end_column": 35},
      "provenance": "source"
    },
    {
      "kind": "branch_true", "caller": "demo:wait_on_nonpositive", "callee": null,
      "location": {"file": "demo.py", "line": 4, "column": 8, "end_line": 4, "end_column": 14},
      "provenance": "source"
    },
    {
      "kind": "call", "caller": "demo:wait_on_nonpositive", "callee": "time.sleep",
      "location": {"file": "demo.py", "line": 5, "column": 9, "end_line": 5, "end_column": 22},
      "provenance": "builtin_model"
    }
  ]
}
~~~

覆盖缺口项为 `{kind, entry, location, detail}`，全局缺口 `entry=null`，无位置时 `location=null`。至少实现：`parse_error`、`ambiguous_module`、`unresolved_call`、`unsupported_syntax`、`unknown_executor`、`decorated_entry`、`unsupported_model_call`、`value_budget`、`analysis_budget`。验收覆盖原因名称和位置，不要求所有信息逐字相同。计时及真实超时之外，同输入和配置的报告顺序须可复现。

## 10. 修改前后对照

`compare` 只读取两份扫描 JSON。验证报告结构，并要求入口列表、入口模式及 `policy_digest` 一致；不一致退出 2 并写出原因。预算不同可对照，并在 `notes` 记录差别。对一个入口而言，一侧覆盖完整要求该侧 `entry_status[entry]` 为 `complete_within_scope` 且没有 `entry=null` 的全局缺口。以 `(entry,anchor)` 匹配，只比较至少一侧有告警的锚点。同一个锚点在任一侧的观察中对应多个不同源码位置时标 `ambiguous`。同一位置的不同执行上下文仍属于同一个位置。

| 结果 | 判定 |
|---|---|
| `persistent` | 两侧都有同一候选；修改版即使另有线程观察，只要仍有 LOOP 告警就保留持续风险 |
| `introduced` | 修改版有候选而基线无，且基线相关入口及全局覆盖完整 |
| `offload_observed` | 基线有告警、修改版无告警；同入口锚点有唯一 WORKER 观察和转移证据，两侧完整 |
| `no_longer_reported` | 基线有告警、修改版没有，两侧完整，但无匹配的卸载证据；API 被换掉或锚点改变可属于此类 |
| `inconclusive` | 某侧覆盖不完整，无法判断新增或消失；已匹配的持续告警仍显示 |
| `ambiguous` | 锚点多义，等待人工核对 |

输出 JSON 顶层：`schema=asyncblockcheck.compare`、`status`、`changes`、各分类 `counts` 和 `notes`。每项 change 含 `entry, anchor, classification, before_locations, after_locations, detail, offload_trace`，无位置或证据时相应数组为空。输入存在部分覆盖、对照歧义时 `status=partial`，其余为 `complete_within_scope`；按入口、锚点排序。`offload_observed` 必带模型来源；自定义边界仍依赖用户契约。它表达已观察到上下文变化，不宣称真实性能改善。

必须演示三种修改：正确 `to_thread(load)` 显示卸载证据；`to_thread(load())` 仍是持续风险；隐藏进未知动态调用只能判为无法判断。不要用告警消失代替修复验证。

## 11. 测试与验收清单

静态单元测试覆盖值合并、名字解析、CFG、形参绑定、调度、摘要通知与报告序列化；集成测试必须调用正式 CLI，比较 JSON 稳定字段和退出码。测试网络、睡眠及文件资源操作用可信夹具探针代替或使用隔离的临时数据。

| 编号 | 交付验收场景 | 预期 |
|---|---|---|
| T01 | 直接阻塞与经过两层同步函数 | 两者告警，第二条有完整路径 |
| T02 | 跨模块、别名、函数实参与函数返回值 | 解析到真实 API 和调用位置 |
| T03 | 自定义同名函数、局部遮蔽、本地同名模块 | 不误配外部库规则 |
| T04 | 短路、常量分支、return 后代码、break/continue | 排除确定不可达项且不误连 CFG |
| T05 | 分支同时产生已知阻塞与未知目标 | 保留已知告警，另报覆盖缺口 |
| T06 | 直接和相互递归、循环重复建协程 | 静态工单结束、报告稳定 |
| T07 | 裸协程、等待、创建任务、等待已提交任务 | 执行时机正确；没有重复调度 |
| T08 | 正确和错误线程卸载、丢弃线程请求 | 不错误抑制实参告警；请求未消费不执行 |
| T09 | 默认执行器、未知执行器、工作线程启动新循环 | 按第 6 节产生上下文和覆盖结果 |
| T10 | 中文位置、解析失败、配置错误、入口缺失、未建模装饰器 | 精确行列，失败或部分覆盖符合契约 |
| T11 | 跨函数矛盾与 SAT、参数重绑、返回值影响分支 | 在正确情况下输出初始入口见证 |
| T12 | 同一候选多路径、目标后抛异常、超时或预算截断 | 只要求目标前缀；未知时保留诊断 |
| T13 | 列表别名读写、分支隔离、跨函数传入/返回、重绑 | 对象身份正确；输入见证不被最终堆污染 |
| T14 | 合法负索引与越界之后的候选 | 合法前缀可以验证，已异常的前缀不能作见证 |
| T15 | 自定义 eager/deferred 边界与错误回调参数 | 语义、来源与覆盖记录正确 |
| T16 | 修复对照、行号移动、重复锚点、覆盖丢失 | 按第 10 节分类，覆盖丢失时输出 `inconclusive` |
| T17 | 安装、文本/JSON、`--require-complete`、预算耗尽 | 干净环境可复现，输出和退出码稳定 |
| T18 | 可信夹具回放 | 至少一个已生成的见证实际命中探针，输入与线程符合报告 |

**成品验收条件：**表中所有场景通过；真实 CLI 能从干净环境安装与运行；规则和验证算法不读取测试答案、不按项目或测试文件名决定结果；普通扫描与见证验证不执行项目代码；报告对照能独立复现。至少完成一份真实项目复核实验，结果如实填写，无发现新缺陷也必须说明覆盖范围。

### 实验报告

1. **标注样例。** 维护至少 30 个正反例，以上述矩阵分层，报告诊断位置和入口级的 precision、recall 与不支持数。见证单独统计有模型数、被排除路径数、未知数、可信回放通过数。排除路径数量不等于删除的诊断数。
2. **基线。** 固定实际使用的 [Ruff ASYNC 规则](https://docs.astral.sh/ruff/rules/blocking-sleep-in-async-function/)、工具版本及命令。内部使用相同 API 集比较“仅入口函数内的直接匹配”“完整静态扫描”“静态加验证”，对照跨函数新增命中、线程区分减少的误报及求解额外耗时。不同规则覆盖的结果分开列出。
3. **真实代码复核。** 固定至少一个项目的 commit/版本、入口、运行环境和脚本。记录文件数、耗时、覆盖缺口及人工分类。无完整真值时只报告经过复核的告警与误报原因，不报整个项目 recall。
4. **答辩演示。** 展示跨函数告警、正确与错误卸载、无解和有见证的分支、共享列表写入这几组例子。给出修复对照报告和可信回放证据，而非展示命中数量本身。

## 12. 交付清单与课程技术映射

交付：源码及锁定依赖、安装/CLI README、本规格、内置规则和契约示例、扫描/对照 JSON 示例、自动化测试、可信夹具回放、实际实验结果和复现脚本。README 必须让开发者从干净 checkout 独立完成创建 Python 3.12 环境、安装、测试、扫描、验证、报告对照和实验复现；不能依赖作者机器路径。

| 课程内容 | 可检查的项目实现 |
|---|---|
| A1–A2 数据流与过程间分析 | 有限抽象域、控制流合并、工作队列、实参与返回摘要 |
| A3–A4 指向与上下文分析 | 函数目标集合、别名跟踪、按调用点与线程上下文区分分析事实 |
| A5 组合分析 | 值状态解析调用，异步语义改变可达执行，调用扩展再反馈至数据流 |
| [B1](b1.md) 符号执行 | 路径条件、调用栈、原始入口符号及有界见证 |
| [B2](b2.md) 数组符号执行 | 列表身份、分支独立堆、共享写入及原始列表输入提取 |
| 自选项目特色 | 明确的 Python 语义、告警证据分层、覆盖报告、线程卸载修复对照 |

语言解析器、SMT 求解器和比较基线可复用；传播算法、执行边界模型、见证解释和对照逻辑由项目实现。
