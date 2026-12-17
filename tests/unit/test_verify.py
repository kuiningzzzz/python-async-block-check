import pytest


def test_mutable_default(analyze):
    v = verdict(
        analyze(
            """
    def swap(xs=[True]):
        prev=xs[0]
        xs[0]=False
        return prev
    async def main():
        if swap() and not swap(): open(0)
    """,
            verify=True,
        )
    )
    assert v["status"] == "model_witness"


def test_generator(analyze):
    r = analyze("""
    def gen():
        open("x")
        yield 1
    async def main(): gen()
    """)
    assert not r["observations"] and r["status"] == "partial"


INT = """
[entry_contract."app:main".n]
type="int"
min=-10
max=10
"""
LIST = (
    INT
    + """
[entry_contract."app:main".xs]
type="int_list"
length=2
min=-5
max=5
"""
)


def verdict(r):
    return r["diagnostics"][0]["verification"]


@pytest.mark.parametrize("shift", [0, 2])
def test_t11(analyze, shift):
    v = verdict(
        analyze(
            f"""
    import time
    def dec(x,/,*,d=0): return x-d
    async def inner(x):
        if x<=0: time.sleep(1)
    async def main(n):
        if n>0:
            n=dec(n,d={shift})
            await inner(n)
    """,
            spec=INT,
        )
    )
    if shift:
        assert v["status"] == "model_witness" and v["inputs"]["n"] in [1, 2]
        assert "await" in [e["kind"] for e in v["witness_trace"]]
    else:
        assert v["status"] == "checked_paths_unsat" and not v["witness_trace"]


def test_t12(analyze):
    r = analyze(
        """
    def wait(n):
        if n<0:
            open(n)
            raise ValueError()
    async def main(n):
        if n>0: wait(n)
        else: wait(n-1)
    """,
        spec=INT,
    )
    v = verdict(r)
    assert v["inputs"]["n"] <= 0 and v["witness_trace"][0]["kind"] == "branch_false"


@pytest.mark.parametrize(
    "body,reason",
    [
        ("while n>0: n-=1", "back edge budget"),
        ("n=unknown(n)", "unknown binding"),
        ("n=n*n", "nonlinear product"),
    ],
)
def test_inconclusive(analyze, body, reason):
    r = analyze(
        f"""
    async def main(n):
        {body}
        if n==10: open(0)
    """,
        spec=INT,
    )
    v = verdict(r)
    assert v["status"] == "inconclusive" and reason in v["reasons"]


def test_t13(analyze):
    v = verdict(
        analyze(
            """
    def touch(a,i):
        a[i]=99
        return a
    def rebind(a): a=[0,0]
    async def main(n,xs):
        if n<0 and xs[0]==3:
            y=touch(xs,n)
            rebind(y)
            if y[0]==99 and len(y)==2: open(0)
    """,
            spec=LIST,
        )
    )
    assert v["inputs"]["n"] == -2 and v["inputs"]["xs"][0] == 3 and v["assumptions"]


@pytest.mark.parametrize(
    "negate,expected", [("", "checked_paths_unsat"), ("not ", "model_witness")]
)
def test_shared(analyze, negate, expected):
    v = verdict(
        analyze(
            f"""
    def disable(a): a[0]=False
    async def main(flag):
        options=[True]
        alias=options
        if flag: disable(alias)
        if flag and {negate}options[0]: open(0)
    """,
            spec='[entry_contract."app:main".flag]\ntype="bool"',
        )
    )
    assert v["status"] == expected


@pytest.mark.parametrize(
    "idx,status", [(-2, "model_witness"), (-3, "checked_paths_unsat"), (2, "checked_paths_unsat")]
)
def test_t14(analyze, idx, status):
    v = verdict(
        analyze(
            f"""
    async def main(n,xs):
        x=xs[{idx}]
        open(x)
    """,
            spec=LIST,
        )
    )
    assert v["status"] == status


def test_loop_run(analyze):
    v = verdict(
        analyze(
            """
    import asyncio
    async def child(n):
        for i in range(2,0,-1):
            if i==2: continue
            if n==i: open(0)
    def main(n): asyncio.run(child(n))
    """,
            spec=INT,
        )
    )
    assert v["inputs"] == {"n": 1}


def test_missing_contract(analyze):
    r = analyze("async def main(n): open(n)", verify=True)
    assert verdict(r)["status"] == "inconclusive"
    assert r["status"] == "complete_within_scope"


def test_bool_list_branch_isolation(analyze):
    v = verdict(
        analyze(
            """
    async def main(xs):
        if xs[0]:
            xs[0]=False
            return
        if not xs[0]: open(0)
    """,
            spec='[entry_contract."app:main".xs]\ntype="bool_list"\nlength=1',
        )
    )
    assert v["inputs"] == {"xs": [False]}
