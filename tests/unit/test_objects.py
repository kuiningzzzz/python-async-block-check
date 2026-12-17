from asyncblockcheck.report import scan


def test_objects(analyze):
    r = analyze(
        """
    import asyncio
    from db import Reader
    class Service:
        def __init__(self,r): self.reader=r
        async def run(self): self.reader.read()
    async def main():
        svc=Service(Reader())
        await svc.run()
        await asyncio.to_thread(svc.reader.read)
    """,
        extra={"db.py": "class Reader:\n    def read(self): open(1)"},
        verify=True,
    )
    assert [o["context"] for o in r["observations"]] == ["LOOP", "WORKER"]
    d = r["diagnostics"][0]
    assert [e["callee"] for e in d["trace"]] == [
        "app:Service.run",
        "db:Reader.read",
        "builtins.open",
    ]
    assert d["verification"]["status"] == "model_witness"


def test_inferred_method(tmp_path):
    f = tmp_path / "app.py"
    f.write_text("""
class Reader:
    def read(self): open("x")
class Service:
    def __init__(self,r: Reader): self.reader=r
    async def serve(self): self.reader.read()
async def main(): pass
""")
    assert scan(f)["entries"] == ["app:main"]
    r = scan(f, include_methods=True, verify=True)
    assert r["diagnostics"][0]["entry"] == "app:Service.serve"
    assert r["diagnostics"][0]["verification"]["status"] == "inconclusive"


def test_descriptor_and_hints(analyze):
    r = analyze("""
    class Base:
        @staticmethod
        def read(): open(1)
        @classmethod
        def work(cls): cls.read()
    class Child(Base): pass
    async def main(service:"Child"): service.work()
    """)
    assert r["diagnostics"][0]["api"] == "builtins.open"


def test_instances_keep_distinct_fields(analyze):
    r = analyze(
        """
    class Box:
        def __init__(self,f): self.cb=f
    def noop(x): pass
    async def main():
        a=Box(open)
        b=Box(noop)
        b.cb(1)
        a.cb(2)
    """,
        verify=True,
    )
    assert len(r["diagnostics"]) == 1
    assert r["diagnostics"][0]["verification"]["status"] == "model_witness"
