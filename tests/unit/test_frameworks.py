from asyncblockcheck.report import scan


def test_fastapi(tmp_path):
    (tmp_path / "app.py").write_text("""
from fastapi import APIRouter as Router, Depends as D
from typing import Annotated
import time
r=Router()
def read(): open("x")
def token(): time.sleep(1)
async def nested(x=D(token)): return read
@r.get("/x")
async def main(cb: Annotated[object,D(nested)]): cb()
@r.post("/y")
def worker(): read()
""")
    r = scan(tmp_path, frameworks=True, verify=True)
    assert r["routes"]["app:main"][0]["path"] == "/x"
    assert r["routes"]["app:worker"][0]["method"] == "POST"
    assert [(o["entry"], o["context"]) for o in r["observations"]] == [
        ("app:main", "LOOP"),
        ("app:worker", "WORKER"),
        ("app:main", "WORKER"),
    ]
    assert r["diagnostics"][0]["verification"]["status"] == "inconclusive"


def test_pool(analyze):
    r = analyze(
        """
    from anyio import to_thread as t
    from starlette.concurrency import run_in_threadpool as pool
    import time
    def a(): time.sleep(1)
    def b(*,x): open(x)
    async def main():
        t.run_sync(open,1)
        await t.run_sync(a,abandon_on_cancel=True)
        await pool(b,x="y")
    """,
        frameworks=True,
    )
    assert [o["context"] for o in r["observations"]] == ["WORKER", "WORKER"]
    assert not r["coverage_gaps"]


def test_starlette(tmp_path):
    p = tmp_path / "app.py"
    p.write_text("""
from starlette.routing import Route
def home(request): open(1)
routes=[Route("/",endpoint=home)]
""")
    r = scan(p, frameworks=True)
    assert r["observations"][0]["context"] == "WORKER"
    assert r["routes"]["app:home"][0]["framework"] == "starlette"


def test_shadow(tmp_path):
    (tmp_path / "fastapi.py").write_text("class FastAPI: pass")
    (tmp_path / "app.py").write_text("""
from fastapi import FastAPI
app=FastAPI()
@app.get("/")
async def ignored(): open(1)
async def main(): pass
""")
    assert scan(tmp_path, frameworks=True)["entries"] == ["app:main"]
