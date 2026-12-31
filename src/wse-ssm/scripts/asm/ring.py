"""One persistent FP32 ring all-reduce kernel shared by all nodes."""

from random import Random
from struct import pack

from .native import command, Register
from .blockisa import (
    finish,
    BSP,
    ND_TO_N8,
    SEND,
    SRC,
    SUBSCRIBE,
    WAIT,
    addi,
    block,
    elf,
    load_constant,
    lwi,
    setc_ne,
    tadd,
    tload,
    tmatmul,
    tstore,
)

TILE = 1024
A = SRC + TILE
B = A + TILE
INBOX = B + TILE
HISTORY = INBOX + TILE


def kernel():
    # Local parameters: next node and number of hops. r7 is the round, r8
    # points at the most recent partial sum, r13 always points at A @ B.
    code = block(
        *load_constant(9, SRC),
        lwi(4, 9),
        addi(19, 4, 0),  # PEER
        lwi(14, 9, 4),
        addi(7, 0, 0),
        *load_constant(8, HISTORY),
        *load_constant(10, A),
        *load_constant(11, B),
        *load_constant(12, INBOX),
        *load_constant(13, HISTORY),
        addi(17, 0, 64),
    )
    code += tload(10) + tload(11, ND_TO_N8) + tmatmul() + tstore(8, cube=True)

    loop = len(code)
    code += command(SUBSCRIBE, addi(7, 7, 1), target=Register(7), counter=1, spr=2)
    code += command(SEND, src=Register(8), dst=INBOX, length=TILE, counter=1)
    code += command(WAIT, spr=2)
    code += block(addi(8, 8, TILE))
    code += tload(13) + tload(12) + tadd() + tstore(8)
    # All readers must finish before any sender can reuse its peer's inbox.
    code += command(BSP, slot=3)
    code += block(setc_ne(7, 14), branch=loop - len(code))
    return code + finish()


def images(count, stride):
    rng = Random(42)
    code = kernel()
    result = []
    for i in range(count):
        params = pack("<II", (i + stride) % count, count - 1)
        matrices = pack("<512f", *(rng.randint(-32, 32) / 8 for _ in range(512)))
        # One inbox, one history Tile per node and a trailing guard.
        data = params.ljust(TILE, b"\xa5") + matrices + b"\xa5" * ((count + 2) * TILE)
        result.append(elf(code, data))
    return result
