"""DeepSeek-V3 MLA wkv_a. Five output bands, eight K shards per band."""

from random import Random
from struct import pack

from .blockisa import (
    ND_TO_N8,
    SEND,
    SRC,
    SUBSCRIBE,
    WAIT,
    T0,
    U0,
    U1,
    addi,
    block,
    elf,
    finish,
    load_constant,
    tadd,
    tload,
    tmatmul,
    tstore,
)
from .native import command

ROWS, COLS, PANELS = 5, 8, 7
X = SRC
W = X + PANELS * 8192
PRODUCT = W + PANELS * 65536
INBOX = PRODUCT + PANELS * 8192
TOTAL = INBOX + 9 * 8192
END = TOTAL + 9 * 8192 + 4096


def width(row):
    return 128 if row < 4 else 64


def kernel(node, schedule):
    row, col = divmod(node, COLS)
    n = width(row)

    def send(src, dst, peer, counter):
        return command(
            SEND, src=src, dst=dst, peer=peer, length=64 * n, counter=counter
        )

    def subscribe(counter, target=1):
        return command(SUBSCRIBE, counter=counter, target=target, spr=2)

    def combine(lhs, rhs, dest):
        code = block(
            *load_constant(10, lhs), *load_constant(11, rhs), *load_constant(12, dest)
        )
        return (
            code
            + tload(10, cols=n)
            + tload(11, cols=n)
            + tadd(cols=n)
            + tstore(12, cols=n)
        )

    def operands(p, *, spill=False):
        output = load_constant(10, PRODUCT + p * 8192) if spill else []
        code = block(
            *load_constant(8, X + p * 8192),
            *load_constant(9, W + p * 65536),
            *output,
            addi(17, 0, 512),
        )
        code += tload(8, cols=128)
        if n != 128:
            code += block(addi(17, 0, n * 4))
        return code + tload(9, ND_TO_N8, rows=128, cols=n)

    def spill_sum(addr):
        return block(*load_constant(10, addr)) + tstore(10, cube=True, cols=n)

    def add_inbox(addr):
        return (
            block(*load_constant(11, addr))
            + tload(11, cols=n)
            + tadd(cols=n, sources=(U0, T0), to_u=True)
        )

    wait = command(WAIT, spr=2)
    matmul = tmatmul(16, n, 128)
    peer = row * COLS + (col + 1) % COLS
    code = b""
    local = schedule in ("tree", "overlap")
    if local:
        # Independent X/W loads push onto T. Products and accumulated sums
        # stay on U, so the next panel can load while the Cube is working.
        code += operands(0) + matmul
        for p in range(1, PANELS):
            if schedule == "overlap" and p == PANELS - 1:
                # Rotate the first six products while computing the seventh.
                src = TOTAL + (p - 2) * 8192
                inbox = INBOX + (p - 1) * 8192
                code += spill_sum(src) + operands(p)
                code += subscribe(0) + send(src, inbox, peer, 0)
                code += matmul + wait + add_inbox(inbox)
            else:
                code += operands(p) + matmul + tadd(cols=n, sources=(U1, U0), to_u=True)
    else:
        # Original six rotations, with Wait before or after the product.
        total = PRODUCT
        for p in range(PANELS):
            code += operands(p, spill=True)
            if p:
                inbox = INBOX + (p - 1) * 8192
                code += subscribe(0, p) + send(total, inbox, peer, 0)
                if schedule == "serial":
                    code += wait
            code += matmul + tstore(10, cube=True, cols=n)
            if p:
                if schedule == "ring":
                    code += wait
                total = TOTAL + (p - 1) * 8192
                code += combine(PRODUCT + p * 8192, inbox, total)

    # A sender publishes its subtotal once and exits. The row root writes
    # the final band to the same address in all four schedules.
    for level, stride in enumerate((1, 2, 4)):
        inbox = INBOX + (6 + level) * 8192
        if col & stride:
            total = TOTAL + (5 + level) * 8192
            if local:
                code += spill_sum(total)
            return code + send(total, inbox, node - stride, level + 1) + finish()
        code += subscribe(level + 1) + wait
        if local:
            code += add_inbox(inbox)
        else:
            dest = TOTAL + (6 + level) * 8192
            code += combine(total, inbox, dest)
            total = dest
    if local:
        code += spill_sum(TOTAL + 8 * 8192)
    return code + finish()


def images(schedule="tree"):
    if schedule not in ("tree", "overlap", "serial", "ring"):
        raise ValueError(schedule)
    rng = Random(7168)

    def matrix(count):
        return pack(f"<{count}f", *(rng.randrange(-8, 9) / 8 for _ in range(count)))

    # Replicate each input shard vertically. Only the last band has 64 columns.
    inputs = [matrix(16 * 128 * PANELS) for _ in range(COLS)]
    result = []
    for node in range(ROWS * COLS):
        row, col = divmod(node, COLS)
        weights = b"".join(
            matrix(128 * width(row)).ljust(65536, b"\xa5") for _ in range(PANELS)
        )
        data = inputs[col] + weights + b"\xa5" * (END - PRODUCT)
        result.append(elf(kernel(node, schedule), data))
    return result


def ops(node, schedule):
    children = sum(node % stride == 0 for stride in (2, 4, 8))
    adds = PANELS - 1 + children
    if schedule in ("tree", "overlap"):
        # X and W per panel, a load per child, a single result store.
        tlsu = 2 * PANELS + children + 1 + (2 if schedule == "overlap" else 0)
    else:
        tlsu = 3 * (PANELS + adds)
    return PANELS, adds, tlsu
