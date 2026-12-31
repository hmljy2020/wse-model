"""Hidden-dimension parallel ReLU FFN, then row and column sums."""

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
    trelu,
    tstore,
)

TILE = 1024
X = SRC + TILE
UP = X + TILE
DOWN = UP + TILE
RAW = DOWN + TILE
HIDDEN = RAW + TILE
PARTIAL = HIDDEN + TILE


def kernel():
    # All cores run identical code. The two words at SRC identify the next
    # node on the horizontal and vertical rings, including wrap-around.
    code = block(
        *load_constant(7, SRC),
        *load_constant(8, X),
        *load_constant(9, UP),
        *load_constant(10, DOWN),
        *load_constant(11, RAW),
        *load_constant(12, HIDDEN),
        *load_constant(13, PARTIAL),
        addi(17, 0, 64),
    )
    code += tload(8) + tload(9, ND_TO_N8) + tmatmul() + tstore(11, cube=True)
    code += trelu() + tstore(12)
    code += tload(12) + tload(10, ND_TO_N8) + tmatmul() + tstore(13, cube=True)

    # r8 is fixed for one axis, r9 walks the inboxes, r10 walks the sums.
    # r11 counts all rounds so C1 can use one cumulative target.
    code += block(lwi(9, 7, 16), addi(10, 13, 0), addi(11, 0, 0))
    for offset in (0, 4):  # reduce each row, then each column
        code += block(
            lwi(4, 7, offset),
            addi(19, 4, 0),  # PEER
            lwi(12, 7, 8 + offset),
            addi(8, 10, 0),
        )
        loop = len(code)
        code += command(
            SUBSCRIBE, addi(11, 11, 1), target=Register(11), counter=1, spr=2
        )
        code += command(SEND, src=Register(10), dst=Register(9), length=TILE, counter=1)
        code += command(WAIT, spr=2)
        code += block(addi(10, 10, TILE))
        code += tload(8) + tload(9) + tadd() + tstore(10)
        code += command(BSP, slot=3)
        code += block(addi(9, 9, TILE), setc_ne(11, 12), branch=loop - len(code))
    return code + finish()


def images(rows, cols):
    rng = Random(73)

    def matrix():
        return pack("<256f", *(rng.randint(-8, 8) / 8 for _ in range(256)))

    code = kernel()
    x = matrix()
    result = []
    count = rows * cols
    rounds = cols + rows - 2
    inbox = PARTIAL + (rounds + 1) * TILE
    for i in range(count):
        row, col = divmod(i, cols)
        east = row * cols + (col + 1) % cols
        south = (i + cols) % count
        params = pack("<5I", east, south, cols - 1, rounds, inbox)
        data = params.ljust(TILE, b"\xa5") + x + matrix() + matrix()
        # Raw, activation, local product, one sum and inbox per round, guard.
        result.append(elf(code, data + b"\xa5" * ((4 + 2 * rounds) * TILE)))
    return result
