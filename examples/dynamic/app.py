import asyncio
import time


def load():
    time.sleep(1)
    return 42


async def fetch():
    return globals()['load']()
