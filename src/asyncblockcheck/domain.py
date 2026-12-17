from dataclasses import dataclass
import operator


@dataclass(frozen=True)
class Atom:
    tag: str
    data: object = None


UNKNOWN = Atom("unknown")
UNBOUND = Atom("unbound")
NUMBER = Atom("number")
LIST = Atom("list")
LOOP = Atom("loop")
PATH = Atom("path")


def literal(x):
    return Atom(type(x).__name__, x)


NONE = literal(None)
CONSTANTS = {"int", "bool", "NoneType", "str", "float", "bytes"}


def one(v):
    return frozenset([v])


ANY = one(UNKNOWN)
MISSING = one(UNBOUND)
EMPTY = frozenset()


def truth(v):
    if v.tag in CONSTANTS:
        return bool(v.data)
    if v.tag in {"fn", "api", "module", "coro", "thread", "task", "loop", "sleep", "path"}:
        return True
    return None


OPS = {
    "Add": operator.add,
    "Sub": operator.sub,
    "Mult": operator.mul,
    "Eq": operator.eq,
    "NotEq": operator.ne,
    "Lt": operator.lt,
    "LtE": operator.le,
    "Gt": operator.gt,
    "GtE": operator.ge,
    "Is": operator.is_,
    "IsNot": operator.is_not,
}


def compute(op, x, y=None):
    if op == "Div" and x == PATH:
        return PATH
    if op == "Not" and truth(x) is not None:
        return literal(not truth(x))
    if x.tag != "int" and y is None:
        return UNKNOWN
    if y is None:
        if op in ("USub", "UAdd"):
            return literal(-x.data if op == "USub" else x.data)
        return UNKNOWN
    if x.tag not in CONSTANTS or y.tag not in CONSTANTS or op not in OPS:
        return UNKNOWN
    # Identity of compiler-interned literals cannot be inferred from AST object identity.
    if op in ("Is", "IsNot") and x.tag == y.tag and x.tag in ("int", "str", "float", "bytes"):
        return UNKNOWN
    if op in ("Add", "Sub", "Mult") and (x.tag != "int" or y.tag != "int"):
        return UNKNOWN
    try:
        result = OPS[op](x.data, y.data)
        # Computed integers widen independently of source literals.
        return NUMBER if type(result) is int and abs(result) > 16 else literal(result)
    except TypeError:
        return UNKNOWN


def join(old, new, merge):
    if old is None:
        return new.copy()
    # Deferred payloads combine integer positional slots and string keyword
    # names. Dict union preserves insertion order without comparing unlike keys.
    return {k: merge(old.get(k, MISSING), new.get(k, MISSING)) for k in old | new}
