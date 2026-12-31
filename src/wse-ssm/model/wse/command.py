"""Device commands and responses shared by the CU, DMA and network interface."""

import pycircuit as ac


@ac.struct
class Command:
    op: ac.u4
    tid: ac.u2
    tag: ac.u8
    src: ac.u27
    dst: ac.u27
    x: ac.u3
    y: ac.u3
    size: ac.u18
    counter: ac.u2
    target: ac.u32
    spr: ac.u2
    mask: ac.u4
    slot: ac.u3
    rows: ac.u18
    src_stride: ac.u27
    dst_stride: ac.u27


@ac.struct
class Response:
    tid: ac.u2
    tag: ac.u8
    op: ac.u4
    result: ac.u64


@ac.struct
class Work:
    cmd: Command
    txn: ac.u32


def reply(cmd: Command, value: ac.u64) -> Response:
    return Response(tid=cmd.tid, tag=cmd.tag, op=cmd.op, result=value)
