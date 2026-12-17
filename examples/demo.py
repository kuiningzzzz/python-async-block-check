import time


def wait_on_nonpositive(x):
    if x <= 0:
        time.sleep(1)


async def possible(n):
    if n > 0:
        wait_on_nonpositive(n - 2)


async def impossible(n):
    if n > 0:
        wait_on_nonpositive(n)


def disable(options):
    options[0] = False


async def shared(flag):
    options = [True]
    alias = options
    if flag:
        disable(alias)
    if flag and options[0]:
        time.sleep(2)


async def shared_possible(flag):
    options = [True]
    if flag:
        disable(options)
    if flag and not options[0]:
        time.sleep(3)
