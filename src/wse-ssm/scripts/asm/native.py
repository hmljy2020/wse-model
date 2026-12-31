"""Experimental register ABI for the isolated timing build."""

from dataclasses import dataclass
from functools import partial

from .blockisa import (
    SUBSCRIBE,
    WAIT,
    WAIT_ANY,
    BSP,
    SEND,
    addi,
    add,
    slli,
    load_constant,
    block,
)


@dataclass(frozen=True)
class Register:
    index: int


def instruction(op, *, collective=False):
    # The SSM patch only interprets these generic flags. The low four
    # bits pass through to the WSE adapter.
    flags = 0x600 | op
    if collective:
        flags |= 0x100
    if op != SUBSCRIBE:
        flags |= 0x80  # reply
        flags |= 0x20 if op == SEND else 0x40  # release or issue fence
    return block(*(addi(1, i, flags) for i in range(2, 6)))


def command(op, *setup, collective=False, **fields):
    """Assemble a marker block. Loops may keep peer and counter in r19/r20."""
    words = list(setup)

    def reg(rd, name):
        value = fields[name]
        if isinstance(value, Register):
            words.append(addi(rd, value.index, 0))
        else:
            words.extend(load_constant(rd, value))

    if op == SEND:
        reg(2, "src")
        reg(3, "dst")
        if "peer" in fields:
            reg(4, "peer")
        else:
            words.append(addi(4, 19, 0))
        if "counter" in fields:
            words.append(addi(4, 4, fields["counter"] << 8))
        else:
            words.extend([slli(5, 20, 8), add(4, 4, 5)])
        words.extend(load_constant(5, fields["length"]))
    elif op == SUBSCRIBE:
        reg(2, "counter")
        reg(3, "target")
        reg(4, "spr")
    else:
        reg(2, {WAIT: "spr", WAIT_ANY: "mask", BSP: "slot"}[op])
    code = block(*words) + instruction(op, collective=collective)
    if op == SEND:
        # Retry failed admission only. SETC.EQ compares TransID against -1.
        code += block(addi(5, 2, 1), (5 << 15) | 0x65, branch=-len(code))
    return code


# One command shared by all four PEs at the same PC.
collective = partial(command, collective=True)
