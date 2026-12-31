"""FP8 ReLU FFN, 16 tokens, 1280 -> 5120 -> 1280 on the 5x8 mesh."""

from random import Random

from .blockisa import (
    ND_TO_N8,
    SEND,
    SRC,
    SUBSCRIBE,
    T0,
    U0,
    U1,
    WAIT,
    addi,
    block,
    elf,
    finish,
    load_constant,
    tadd,
    tcvt_e4m3,
    tload,
    tmatmul,
    trelu,
    tstore,
)
from .native import command

NODES, COLS, PANELS, WIDTH = 40, 8, 10, 128
ACT = 16 * WIDTH  # E4M3 panel
WEIGHT = WIDTH * WIDTH
TILE = 4 * ACT  # FP32 reduction panel
X = SRC
UP = X + PANELS * ACT
DOWN = UP + PANELS * WEIGHT
HIDDEN = DOWN + PANELS * WEIGHT
TOTAL = HIDDEN + TILE
EAST = TOTAL + PANELS * TILE
SOUTH = EAST + PANELS * TILE
END = SOUTH + PANELS * TILE + 4096


def children(node):
    # Each row reduces west. Column zero also reduces north.
    if node % COLS == 0 and node + COLS < NODES:
        return (EAST, SOUTH)
    return (EAST,) if node % COLS < COLS - 1 else ()


def product(x, w):
    code = block(*load_constant(8, x), *load_constant(9, w), addi(17, 0, WIDTH))
    code += tload(8, cols=WIDTH, fp8=True)
    code += tload(9, ND_TO_N8, rows=WIDTH, cols=WIDTH, fp8=True)
    return code + tmatmul(16, WIDTH, WIDTH, fp8=True)


def kernel(node):
    # One 128-channel hidden shard per node. Accumulate across input panels
    # before applying ReLU and requantizing on the Vector unit.
    code = product(X, UP)
    for p in range(1, PANELS):
        code += product(X + p * ACT, UP + p * WEIGHT)
        code += tadd(WIDTH, sources=(U1, U0), to_u=True)
    code += trelu(WIDTH) + tcvt_e4m3(WIDTH)
    code += block(*load_constant(10, HIDDEN)) + tstore(10, cols=WIDTH, fp8=True)

    # Stream one output panel at a time along mesh edges. Each child owns
    # one arrival counter and a distinct inbox for each panel.
    for p in range(PANELS):
        offset = p * TILE
        code += product(HIDDEN, DOWN + p * WEIGHT)
        code += block(addi(17, 0, 4 * WIDTH), *load_constant(10, TOTAL + offset))
        for counter, inbox in enumerate(children(node), 1):
            code += command(SUBSCRIBE, counter=counter, target=p + 1, spr=2)
            code += command(WAIT, spr=2)
            code += block(*load_constant(11, inbox + offset))
            code += tload(11, cols=WIDTH)
            code += tadd(WIDTH, sources=(U0, T0), to_u=True)
        code += tstore(10, cols=WIDTH, cube=True)
        if node:
            dest, counter, hop = (EAST, 1, 1) if node % COLS else (SOUTH, 2, COLS)
            code += command(
                SEND,
                src=TOTAL + offset,
                dst=dest + offset,
                peer=node - hop,
                length=TILE,
                counter=counter,
            )
    return code + finish()


def images():
    # E4M3 encoding of multiples of 1/8 from -1 to 1, with unit scale.
    positive = (0, 0x20, 0x28, 0x2C, 0x30, 0x32, 0x34, 0x36, 0x38)
    values = tuple(v | 0x80 for v in positive[:0:-1]) + positive
    rng = Random(1280)
    x = bytes(rng.choices(values, k=PANELS * ACT))
    result = []
    for node in range(NODES):
        weights = bytes(rng.choices(values, k=2 * PANELS * WEIGHT))
        result.append(elf(kernel(node), x + weights + b"\xa5" * (END - HIDDEN)))
    return result


def ops(node):
    adds = PANELS * len(children(node))
    return 2 * PANELS, PANELS + 1 + adds, 5 * PANELS + 1 + adds
