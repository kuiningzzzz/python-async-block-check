from fastapi import FastAPI, Depends
from anyio import to_thread
import time

app = FastAPI()


def lookup():
    time.sleep(1)


async def check():
    lookup()


@app.get("/items")
async def items(auth=Depends(check)):
    await to_thread.run_sync(lookup)


@app.get("/sync")
def sync():
    lookup()
