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
            case ast.Constant() if type(n.value) in (int, str, bool, bytes, float, type(None)):
                return self.value("Const", n, n.value)
            case ast.Attribute():
                return self.value("ReadAttr", n, self.expr(n.value), n.attr)
            case ast.Await():
                return self.value("Await", n, self.expr(n.value))
            case ast.NamedExpr():
                result = self.expr(n.value)
                self.assign(n.target, result)
                return result
            case ast.Dict():
                # A key and its value are evaluated together, not in two batches.
                for key, value in zip(n.keys, n.values):
                    if key is not None:
                        self.expr(key)
                    self.expr(value)
                return self.gap(n)
            case ast.Tuple() | ast.Set() | ast.JoinedStr():
                for x in n.values if isinstance(n, ast.JoinedStr) else n.elts:
                    self.expr(x)
                return self.gap(n)
            case ast.FormattedValue():
                self.expr(n.value)
                if n.format_spec is not None:
                    self.expr(n.format_spec)
                return self.gap(n)
            case ast.Starred():
                self.expr(n.value)
                return self.gap(n)
            case ast.Slice():
                for part in (n.lower, n.upper, n.step):
                    if part is not None:
                        self.expr(part)
                return self.gap(n)
            case ast.List():
                return self.value("List", n, tuple(map(self.expr, n.elts)))
            case ast.Subscript():
                return self.value("LoadItem", n, self.expr(n.value), self.expr(n.slice))
            case ast.Call():
                fn = self.expr(n.func)
                # Literal unpacking has fixed arity, including gather(*(a(), b())).
                args = []
                for x in n.args:
                    if isinstance(x, ast.Starred) and isinstance(x.value, (ast.List, ast.Tuple)):
                        args.extend(x.value.elts)
                    else:
                        args.append(x)
                pos = tuple(self.expr(x.value if isinstance(x, ast.Starred) else x) for x in args)
                kw = tuple((k.arg, self.expr(k.value)) for k in n.keywords)
                if any(isinstance(x, ast.Starred) for x in args) or any(k is None for k, _ in kw):
                    return self.value("UnpackedCall", n, fn)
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
            self.emit("Patch", n, None, self.expr(n.value), n.attr, v)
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
                case ast.AugAssign(target=ast.Subscript()):
                    base = self.expr(n.target.value)
                    index = self.expr(n.target.slice)
                    old = self.value("LoadItem", n.target, base, index)
                    new = self.value("Binary", n, type(n.op).__name__, old, self.expr(n.value))
                    self.emit("StoreItem", n.target, None, base, index, new)
                case ast.Assert():
                    test = self.expr(n.test)
                    branch = self.emit("Branch", n.test, None)
                    if n.msg is not None:
                        self.expr(n.msg)
                    self.emit("Raise", n, None)
                    self.patch(branch, test, len(self.code), branch + 1)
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
                case ast.Try() | ast.TryStar():
                    self.try_regions(n)
                case ast.Break() | ast.Continue() if self.loops:
                    self.loops[-1].append(self.emit("Jump", n, None))
                case ast.With() | ast.AsyncWith():
                    self.expr(n.items[0].context_expr)
                    self.gap(n)
                case _:
                    self.gap(n)

    def try_regions(self, n):
        """Explore possible exception regions; never certify an exception path.

        Alternative entries start with pre-try bindings. The extra finally
        alternative covers abrupt exits (including return in the try body).
        """
        unknown = self.gap(n, "exception flow")
        exits = []
        for handler in n.handlers:
            branch = self.emit("Branch", n, None)
            if handler.type:
                self.expr(handler.type)
            if handler.name:
                self.emit("Bind", handler, handler.name, unknown)
            self.statements(handler.body)
            exits.append(self.emit("Jump", handler, None))
            self.patch(branch, unknown, branch + 1, len(self.code))
        if n.finalbody:
            abrupt = self.emit("Branch", n, None)
        self.statements(n.body)
        self.statements(n.orelse)
        for j in exits:
            self.patch(j, len(self.code))
        if n.finalbody:
            self.patch(abrupt, unknown, abrupt + 1, len(self.code))
            self.statements(n.finalbody)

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
