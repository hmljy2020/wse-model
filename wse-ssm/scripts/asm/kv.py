"""DeepSeek V4.1 KV projection. K is sharded by node and N by hardware thread."""

from random import Random
from struct import pack

from .native import collective, Register
from .blockisa import (
    finish,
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
    swi,
    tadd,
    thread_id,
    per_pe,
    rendezvous,
    tload,
    tmatmul,
    tstore,
)

# The first 12 bytes describe the parent, its counter, and its inbox.
LOADED, READY, ARRIVED, SENT = 32, 48, 64, 68
X = SRC + 4096
WEIGHTS = X + 4096
PARTIAL = WEIGHTS + 4 * 65536
LEFT = PARTIAL + 16384
RIGHT = LEFT + 16384
SUM = RIGHT + 16384


def release(offset):
    return block(addi(4, 0, 1), swi(4, 7, offset))


def receive(children, large):
    code = b""
    for child in range(children):
        code += collective(
            SUBSCRIBE, counter=child + 1, target=1 if large else 16, spr=2
        )
        code += collective(WAIT, spr=2)
    return code + release(ARRIVED)


def reduce_tiles(children):
    # Elementwise TADD sees a whole 16x64 M16 band. The bytes before and
    # after the reduction are in the original contiguous 8x128 row order.
    code = block(*per_pe(8, PARTIAL, 12), *per_pe(10, SUM, 12), addi(17, 0, 256))
    code += tload(8, cols=64, four_pe=True)
    for inbox in (LEFT, RIGHT)[:children]:
        code += block(*per_pe(9, inbox, 12))
        code += tload(9, cols=64, four_pe=True) + tadd(cols=64, four_pe=True)
    return code + tstore(10, cols=64, four_pe=True)


def send(source, large):
    # One 16 KiB descriptor or sixteen 1 KiB descriptors cover the same panels.
    code = block(
        lwi(4, 7),
        addi(19, 4, 0),  # PEER
        lwi(4, 7, 4),
        addi(20, 4, 0),  # COUNTER
        lwi(12, 7, 8),  # destination
        *load_constant(11, source),
        addi(13, 0, 0),
        addi(18, 0, 1 if large else 16),
    )
    loop = len(code)
    code += collective(
        SEND, src=Register(11), dst=Register(12), length=16384 if large else 1024
    )
    code += block(
        addi(11, 11, 1024),
        addi(12, 12, 1024),
        addi(13, 13, 1),
        setc_ne(13, 18),
        branch=loop - len(code),
    )
    return code + release(SENT)


def kernel(children, root, large):
    code = thread_id(14)
    code += block(
        *load_constant(7, SRC),
        *per_pe(16, SRC, 2),
        *load_constant(8, X),
        *per_pe(9, WEIGHTS, 16),
        *per_pe(10, PARTIAL, 12),
        addi(17, 0, 512),
    )
    code += tload(8, rows=8, cols=128, four_pe=True)
    code += tload(9, ND_TO_N8, rows=128, cols=128, four_pe=True)
    # Make all four matmuls ready together after the shared TLSU loads.
    code += rendezvous(LOADED)
    code += tmatmul(8, 128, 128, four_pe=True)
    code += tstore(10, cube=True, rows=8, cols=128, four_pe=True)
    if children:
        code += receive(children, large) + reduce_tiles(children)
    code += rendezvous(READY)
    if not root:
        code += send(SUM if children else PARTIAL, large)
    return code + finish()


def images(count=40, *, large=False):
    rng = Random(1017)

    def matrix(rows, cols):
        return pack(
            f"<{rows * cols}f", *(rng.randrange(-8, 9) / 8 for _ in range(rows * cols))
        )

    result = []
    for i in range(count):
        children = min(2, max(0, count - 2 * i - 1))
        parent = (i - 1) // 2 if i else 0
        counter = 1 if i % 2 else 2
        dest = LEFT if i % 2 else RIGHT
        data = pack("<3I", parent, counter, dest).ljust(4096, b"\0")
        data += matrix(8, 128)
        data += b"".join(matrix(128, 128) for _ in range(4))
        data += b"\xa5" * (4 * 16384 + 4096)
        result.append(elf(kernel(children, i == 0, large), data))
    return result
