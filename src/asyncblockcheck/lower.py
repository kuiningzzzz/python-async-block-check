"""Linear CFG. Each instruction is a single-operation basic block.
Ordinary successors fall through, branches and jumps have explicit targets.
"""

import ast
from .ir import Instruction


class Lower:
    def __init__(self, node):
        self.code = []
        self.loops = []
        self.statements(node.body)
        self.emit("Return", node, None, None)

    def emit(self, op, node, dest, *args):
        self.code.append(Instruction(op, node, dest, args))
        return len(self.code) - 1

    def patch(self, index, *args):
        self.code[index].args = args

    def temp(self):
        return f"#{len(self.code)}"

    def value(self, op, node, *args):
        name = self.temp()
        self.emit(op, node, name, *args)
        return name

    def gap(self, node, reason=None):
        return self.value("Gap", node, reason or type(node).__name__)

    def expr(self, n):
        match n:
            case ast.Name():
                return self.value("Name", n, n.id)
            case ast.Constant() if type(n.value) in (int, str, bool, type(None)):
                return self.value("Const", n, n.value)
            case ast.Attribute():
                return self.value("ReadAttr", n, self.expr(n.value), n.attr)
            case ast.Await():
                return self.value("Await", n, self.expr(n.value))
            case ast.List():
                return self.value("List", n, tuple(map(self.expr, n.elts)))
            case ast.Subscript():
                return self.value("LoadItem", n, self.expr(n.value), self.expr(n.slice))
            case ast.Call():
                fn = self.expr(n.func)
                pos = tuple(self.expr(x.value if isinstance(x, ast.Starred) else x) for x in n.args)
                kw = tuple((k.arg, self.expr(k.value)) for k in n.keywords)
                if any(isinstance(x, ast.Starred) for x in n.args) or any(k is None for k, _ in kw):
                    return self.gap(n, "argument unpacking")
                return self.value("Call", n, fn, pos, kw)
            case ast.UnaryOp():
                return self.value("Unary", n, type(n.op).__name__, self.expr(n.operand))
            case ast.BinOp():
                return self.value(
                    "Binary", n, type(n.op).__name__, self.expr(n.left), self.expr(n.right)
                )
            case ast.BoolOp() | ast.Compare():
                compare = isinstance(n, ast.Compare)
                left = self.expr(n.left if compare else n.values[0])
                result = self.temp()
                self.emit("Bind", n, result, left)
                jumps = []
                for i, arg in enumerate(n.comparators if compare else n.values[1:]):
                    if i or not compare:
                        jumps.append(
                            self.emit("Branch", n if compare else n.values[i], None, result)
                        )
                    right = self.expr(arg)
                    if compare:
                        self.emit("Binary", n, result, type(n.ops[i]).__name__, left, right)
                    else:
                        self.emit("Bind", arg, result, right)
                    left = right
                for j in jumps:
                    targets = (j + 1, len(self.code))
                    if not compare and isinstance(n.op, ast.Or):
                        targets = targets[::-1]
                    self.patch(j, result, *targets)
                return result
            case ast.IfExp():
                cond = self.expr(n.test)
                branch = self.emit("Branch", n.test, None)
                result = self.temp()
                self.emit("Bind", n, result, self.expr(n.body))
                jump = self.emit("Jump", n, None)
                self.patch(branch, cond, branch + 1, len(self.code))
                self.emit("Bind", n, result, self.expr(n.orelse))
                self.patch(jump, len(self.code))
                return result
            case _:
                return self.gap(n)

    def assign(self, n, v):
        if isinstance(n, ast.Name):
            self.emit("Bind", n, n.id, v)
        elif isinstance(n, ast.Subscript):
            self.emit("StoreItem", n, None, self.expr(n.value), self.expr(n.slice), v)
        elif isinstance(n, ast.Attribute):
            self.emit("Patch", n, None, self.expr(n.value), n.attr)
        else:
            self.gap(n, "assignment target")

    def statements(self, body):
        for n in body:
            match n:
                case ast.Pass():
                    continue
                case ast.Import() | ast.ImportFrom():
                    self.emit("Import", n, None)
                case ast.Expr():
                    self.expr(n.value)
                case ast.Assign() | ast.AnnAssign():
                    if n.value:
                        v = self.expr(n.value)
                        for target in n.targets if isinstance(n, ast.Assign) else [n.target]:
                            self.assign(target, v)
                case ast.AugAssign(target=ast.Name()):
                    self.assign(
                        n.target,
                        self.value(
                            "Binary",
                            n,
                            type(n.op).__name__,
                            self.expr(n.target),
                            self.expr(n.value),
                        ),
                    )
                case ast.Return():
                    self.emit("Return", n, None, self.expr(n.value) if n.value else None)
                case ast.Raise():
                    if n.exc:
                        self.expr(n.exc)
                    if n.cause:
                        self.expr(n.cause)
                    self.emit("Raise", n, None)
                case ast.If():
                    cond = self.expr(n.test)
                    branch = self.emit("Branch", n.test, None)
                    self.statements(n.body)
                    jump = self.emit("Jump", n, None)
                    self.patch(branch, cond, branch + 1, len(self.code))
                    self.statements(n.orelse)
                    self.patch(jump, len(self.code))
                case ast.While() | ast.For():
                    self.loop(n)
                case ast.Break() | ast.Continue() if self.loops:
                    self.loops[-1].append(self.emit("Jump", n, None))
                case ast.With() | ast.AsyncWith():
                    self.expr(n.items[0].context_expr)
                    self.gap(n)
                case _:
                    self.gap(n)

    def loop(self, n):
        counted = isinstance(n, ast.For)
        if counted:
            call = n.iter
            if not (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Name)
                and call.func.id == "range"
                and not call.keywords
                and 1 <= len(call.args) <= 3
            ):
                self.expr(call)
                self.gap(n)
                return
            fn = self.expr(call.func)
            args = list(map(self.expr, call.args))
            self.emit("Range", call, None, fn)
            try:
                step = ast.literal_eval(call.args[2]) if len(args) == 3 else 1
            except (ValueError, TypeError):
                step = None
            if type(step) is not int or step == 0:
                self.gap(call, "range step")
                return
            start = args[0] if len(args) > 1 else self.value("Const", call, 0)
            stop = args[1] if len(args) > 1 else args[0]
            stride = self.value("Const", call, step)
            index = self.value("Bind", call, start)
            head = len(self.code)
            cond = self.value("Binary", call, "Lt" if step > 0 else "Gt", index, stop)
        else:
            head = len(self.code)
            cond = self.expr(n.test)
        branch = self.emit("Branch", n.iter if counted else n.test, None)
        if counted:
            self.assign(n.target, index)
        self.loops.append([])
        self.statements(n.body)
        latch = len(self.code)
        if counted:
            self.emit("Binary", call, index, "Add", index, stride)
        self.emit("Jump", n, None, head)
        end = len(self.code)
        self.patch(branch, cond, branch + 1, end)
        for j in self.loops.pop():
            self.patch(j, end if isinstance(self.code[j].node, ast.Break) else latch)
        if n.orelse:
            self.gap(n, "loop else")
