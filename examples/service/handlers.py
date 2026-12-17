"""Static input only. Neither the router nor the files need to exist for scanning."""
import asyncio
from pathlib import Path

from webapp import router


async def read_config():
    return (Path("data") / "config.json").read_text(encoding="utf-8")


def read_cache():
    return Path("cache.bin").read_bytes()


@router.get("/snapshot")
async def snapshot():
    return await asyncio.gather(read_config(), asyncio.to_thread(read_cache))
