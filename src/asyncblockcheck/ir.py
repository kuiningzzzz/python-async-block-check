from collections import deque
from dataclasses import dataclass, field
import ast


@dataclass(frozen=True, order=True)
class SiteId:
    file: str
    line: int
    column: int
    end_line: int
    end_column: int
    kind: str

    @property
    def location(self):
        return {k: v for k, v in vars(self).items() if k != "kind"}


@dataclass(frozen=True, order=True)
class FunctionId:
    module: str
    name: str
    site: SiteId

    @property
    def label(self):
        return f"{self.module}:{self.name}"


@dataclass
class Instruction:
    op: str
    node: ast.AST
    dest: str | None
    args: tuple


@dataclass
class Function:
    id: FunctionId
    node: ast.FunctionDef | ast.AsyncFunctionDef
    locals: set[str]
    code: list[Instruction]
    live: list[set[str]] = field(init=False)
    generator: bool = field(init=False)

    def __post_init__(self):
        self.generator = False
        nodes = list(self.node.body)
        while nodes:
            node = nodes.pop()
            if isinstance(node, (ast.Yield, ast.YieldFrom)):
                self.generator = True
                break
            if not isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
            ):
                nodes.extend(ast.iter_child_nodes(node))

        # Kill dead locals as well as temporaries. Otherwise thousands of
        # independent assignments consume quadratic space in the solver.
        def temps(items):
            for x in items:
                if isinstance(x, tuple):
                    yield from temps(x)
                elif isinstance(x, str) and x.startswith("#"):
                    yield x

        self.live = [set(temps(ins.args)) if ins.op != "Const" else set() for ins in self.code]
        pred = [[] for _ in self.code]
        for pc, ins in enumerate(self.code):
            if ins.op == "Name" and ins.args[0] in self.locals:
                self.live[pc].add(ins.args[0])
            if ins.op in ("Return", "Raise"):
                continue
            targets = {"Jump": ins.args, "Branch": ins.args[1:]}.get(ins.op, (pc + 1,))
            for dest in targets:
                pred[dest].append(pc)
        work = deque(reversed(range(len(self.code))))
        while work:
            pc = work.popleft()
            for parent in pred[pc]:
                new = self.live[pc] - {self.code[parent].dest}
                if not new <= self.live[parent]:
                    self.live[parent].update(new)
                    work.append(parent)

    @property
    def asynchronous(self):
        return isinstance(self.node, ast.AsyncFunctionDef)
