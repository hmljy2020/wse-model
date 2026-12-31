"""Each of four PEs copies a panel before and after a node-to-node exchange."""

from struct import pack
from .native import collective, Register
from .blockisa import (
    finish,
    BSP,
    SEND,
    SRC,
    SUBSCRIBE,
    WAIT,
    addi,
    block,
    elf,
    load_constant,
    lwi,
    thread_id,
    per_pe,
    rendezvous,
    tload,
    tstore,
)

PANEL = 1024
INPUT = SRC + 4096
OUTBOX = INPUT + 4096
INBOX = OUTBOX + 4096
OUTPUT = INBOX + 4096


def images(count, *, warm=False):
    code = thread_id(14)
    code += block(
        *load_constant(7, SRC),
        *per_pe(16, SRC, 2),
        *per_pe(8, INPUT, 10),
        *per_pe(9, OUTBOX, 10),
        *per_pe(10, INBOX, 10),
        *per_pe(11, OUTPUT, 10),
        addi(17, 0, 64),
    )
    if warm:
        # Complete a real read before either peer may overwrite the inbox.
        code += block(*per_pe(12, OUTPUT + 4096, 10))
        code += tload(10, four_pe=True) + tstore(12, four_pe=True)
        code += collective(BSP, slot=1)
    code += tload(8, four_pe=True) + tstore(9, four_pe=True) + rendezvous(32)
    commands = collective(SUBSCRIBE, counter=1, target=4, spr=2)
    for i in range(4):
        commands += collective(
            SEND,
            lwi(4, 7),
            peer=Register(4),
            src=OUTBOX + i * PANEL,
            dst=INBOX + i * PANEL,
            length=PANEL,
            counter=1,
        )
    commands += collective(WAIT, spr=2)
    code += commands
    code += tload(10, four_pe=True) + tstore(11, four_pe=True) + rendezvous(48)
    code += collective(BSP, slot=2)
    code += finish()
    result = []
    for i in range(count):
        data = pack("<I", (i + 1) % count).ljust(4096, b"\0")
        data += pack("<1024f", *(i * 1024 + j for j in range(1024)))
        data += b"\xa5" * (2 * 4096)
        if warm:
            data += b"\x5a" * 4096
        result.append(elf(code, data + b"\xa5" * (4096 + 128)))
    return result
