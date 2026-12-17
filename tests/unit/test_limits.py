import pytest

from asyncblockcheck.compare import compare
from asyncblockcheck.models import Policy


@pytest.mark.parametrize(
    "data",
    [
        "[[wrong]]",
        "[[blocking]]\nsymbol='f'\nmessage='a'\nhint='h'",
        "[[blocking]]\nsymbol='a.f'\nmessage='a'",
        "[[blocking]]\nsymbol='time.sleep'\nmessage='a'\nhint='h'",
        "[[blocking]]\nsymbol='a.f'\nmessage='a'\nhint='h'\nother=1",
        "[[worker_boundary]]\nsymbol='a.f'\ncallback_arg=true\ndispatch='eager'",
        "[[worker_boundary]]\nsymbol='asyncio.run'\ncallback_arg=0\ndispatch='eager'",
        "[[worker_boundary]]\nsymbol='a.f'\ncallback_arg=0\ndispatch='maybe'",
        "[[blocking]]\nsymbol='a.f'\nmessage='a'\nhint='h'\n[[worker_boundary]]\nsymbol='a.f'\ncallback_arg=0\ndispatch='eager'",
    ],
)
def test_bad_rules(tmp_path, data):
    path = tmp_path / "rules.toml"
    path.write_text(data)
    with pytest.raises(ValueError):
        Policy(path)


@pytest.mark.parametrize(
    "fields",
    [
        "type='float'",
        "type='int'\nmin=0\nmax=false",
        "type='bool_list'\nlength=17",
        "type='int'\nmin=2\nmax=0",
        "type='int_list'\nmin=1\nmax=2",
        "type='bool'\nextra=1",
    ],
)
def test_bad_contract(analyze, fields):
    with pytest.raises(ValueError):
        analyze("async def main(x): pass", spec='[entry_contract."app:main".x]\n' + fields)


def test_reconfigured(analyze):
    r = analyze("""
    import asyncio,time
    async def main(pool):
        loop=asyncio.get_running_loop()
        loop.set_default_executor(pool)
        loop.run_in_executor(None,time.sleep,1)
    """)
    assert not r["observations"] and r["coverage_gaps"][0]["kind"] == "unknown_executor"


def test_repeated_await(analyze):
    r = analyze(
        """
    async def work(): pass
    async def main():
        c=work()
        await c
        await c
        open("x")
    """,
        verify=True,
    )
    assert r["diagnostics"][0]["verification"]["status"] == "checked_paths_unsat"


def test_global_coverage_blocks_removal(analyze):
    before = analyze("async def main(): open(1)")
    after = analyze("async def main(): pass", extra={"broken.py": "("})
    assert compare(before, after)["counts"]["inconclusive"] == 1


def test_local_wrapper_contract(analyze):
    r = analyze(
        """
    import time
    def submit(cb): cb(1)
    def work(): time.sleep(1)
    async def main(): submit(work)
    """,
        policy="""
    [[worker_boundary]]
    symbol="app.submit"
    callback_arg=0
    dispatch="eager"
    """,
    )
    assert not r["diagnostics"] and r["observations"][0]["context"] == "WORKER"


def test_package_submodule(analyze):
    r = analyze(
        """
    from pkg import work
    async def main(): work.read()
    """,
        extra={"pkg/__init__.py": "from . import work", "pkg/work.py": "def read(): open(1)"},
    )
    assert r["diagnostics"][0]["api"] == "builtins.open"


def test_no_loop(analyze):
    r = analyze("""
    import asyncio
    async def child(): open(1)
    def main():
        asyncio.create_task(child())
        open(2)
    """)
    assert not r["observations"]


def test_sync(analyze):
    r = analyze("def main(): open(1)")
    assert r["observations"][0]["context"] == "SYNC" and not r["diagnostics"]


def test_dynamic_patch(analyze):
    r = analyze(
        """
    import time
    time.sleep = fake
    async def main(): time.sleep(1)
    """,
        verify=True,
    )
    assert not r["observations"] and r["status"] == "partial"
