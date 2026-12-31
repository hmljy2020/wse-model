"""Two bare-metal cores send a cross-row Tile and reply with one word."""

from struct import pack

from .native import command
from .blockisa import (
    finish,
    BSP,
    SEND,
    SRC,
    SUBSCRIBE,
    WAIT,
    WAIT_ANY,
    addi,
    block,
    elf,
    load_constant,
    lwi,
    swi,
)

DST = 0x207FC
REPLY = 0x21000


def kernel(node, length):
    code = b""
    if node == 0:
        code += command(SUBSCRIBE, counter=2, target=1, spr=3)
        code += block(*load_constant(7, SRC), lwi(4, 7), addi(4, 4, 7), swi(4, 7))
        code += command(SEND, src=SRC, dst=DST, peer=1, length=length, counter=1)
        code += command(WAIT_ANY, mask=8)
        code += block(addi(4, 2, 0), *load_constant(7, REPLY), swi(4, 7, 4))
    else:
        code += command(SUBSCRIBE, counter=1, target=1, spr=2)
        code += command(WAIT, spr=2)
        code += block(
            *load_constant(7, DST),
            lwi(4, 7),
            addi(4, 4, 57),
            *load_constant(7, REPLY),
            swi(4, 7),
        )
        code += command(SEND, src=REPLY, dst=REPLY, peer=0, length=4, counter=2)
    code += command(BSP, slot=3)
    return code + finish()


def images(length):
    size = REPLY - SRC + 8
    a = bytearray((i * 37 + 13) % 256 for i in range(size))
    a[:4] = pack("<I", 35)
    b = b"\xa5" * size
    return [elf(kernel(0, length), a), elf(kernel(1, length), b)]
