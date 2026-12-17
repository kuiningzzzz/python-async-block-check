import time


def wait(x):
    if x == 2:
        time.sleep(x)


async def main(n):
    if n > 0:
        wait(n - 1)
