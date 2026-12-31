"""Push DMA. Descriptors, source slicing and destination completion."""

# ruff: noqa: F823, F841 -- pyCircuit rules update captured registers.
import pycircuit as ac
from wse.command import Command, Work
from wse.router import Tile


@ac.module
def SubmissionQueue():
    # Dequeue after the last source fragment is selected. The transaction
    # slot remains occupied until its remote acknowledgement arrives.
    descriptors = ac.queue[Work](depth=8, ready_policy="local_occupancy")
    started: ac.u8 = 0
    finished: ac.u8 = 0
    serial: ac.u32 = 0
    generations: ac.table[8, ac.u32] = 0
    one: ac.u8 = 1

    @ac.method
    def active() -> ac.u8:
        return started ^ finished

    @ac.method
    def full() -> ac.u1:
        busy = started ^ finished
        return busy[serial[0:3]] | ~descriptors.ready

    @ac.method
    def submit(cmd: Command) -> ac.u64:
        index = serial[0:3]
        descriptors.push(Work(cmd=cmd, txn=serial))
        generations[index] = serial
        result: ac.u64 = serial
        started = started ^ (one << index)
        serial = serial + 1
        return result

    @ac.method
    def ack(txn: ac.u32) -> None:
        index = txn[0:3]
        assert started[index] != finished[index], "inactive DMA acknowledgement"
        assert generations[index] == txn, "stale DMA acknowledgement"
        finished = finished ^ (one << index)

    @ac.method
    def valid() -> ac.u1:
        return descriptors.valid

    @ac.method
    def head() -> Work:
        return descriptors.peek()

    @ac.method
    def pop() -> Work:
        return descriptors.pop()


@ac.struct
class Fragment:
    src: ac.u27
    packet: Tile
    end: ac.u1
    src_stride: ac.u27
    dst_stride: ac.u27


def idle_fragment() -> Fragment:
    return Fragment()


@ac.module
def TxEngine(sq: SubmissionQueue):
    row: ac.u18 = 0
    col: ac.u18 = 0
    src_delta: ac.u27 = 0
    dst_delta: ac.u27 = 0
    seq: ac.u18 = 0

    @ac.method
    def preview(node: ac.u32) -> Fragment:
        work = sq.head()
        cmd = work.cmd
        left = cmd.size - col
        n: ac.u11 = left[0:11]
        if left > 1024:
            n = 1024
        end = left <= 1024
        last = end & ((row + 1) == cmd.rows)
        advance: ac.u27 = col
        # Only Push reuses byte-enable bits for sequence and tail.
        high: ac.bits[256] = seq[11:18]
        marks: ac.bits[256] = 1 if last else 0
        packet = Tile(
            x=cmd.x,
            y=cmd.y,
            dst=cmd.dst + dst_delta + advance,
            data=0,
            length=n,
            counter=cmd.counter,
            kind=0,
            source=node,
            txn=work.txn,
            enables=marks | (high << 2),
            offset=seq[0:11],
        )
        src = cmd.src + src_delta + advance
        return Fragment(
            src=src,
            packet=packet,
            end=end,
            src_stride=cmd.src_stride,
            dst_stride=cmd.dst_stride,
        )

    @ac.method
    def consume(piece: Fragment) -> None:
        # Advance only after the source banks and TX credit are granted.
        seq = seq + 1
        if piece.end:
            col = 0
            src_delta = src_delta + piece.src_stride
            dst_delta = dst_delta + piece.dst_stride
            row = row + 1
        else:
            col = col + 1024
        if piece.packet.enables[0]:
            consumed = sq.pop()
            assert consumed.txn == piece.packet.txn, "descriptor changed"
            src_delta = 0
            dst_delta = 0
            seq = 0
            row = 0


@ac.module
def RxEngine():
    # One entry per source and transaction slot. A tail can precede other
    # fragments. Count only committed fragments on the reliable mesh.
    seen: ac.table[512, ac.u18] = 0
    expected: ac.table[512, ac.u18] = 0

    @ac.method
    def committed(t: Tile) -> ac.u1:
        source: ac.u9 = t.source[0:6]
        slot: ac.u9 = t.txn[0:3]
        key = (source << 3) | slot
        seen[key] = seen[key] + 1
        if t.enables[0]:
            low: ac.u18 = t.offset
            high: ac.u18 = t.enables[2:9]
            expected[key] = (low | (high << 11)) + 1
        done = seen[key] == expected[key]
        if done:
            seen[key] = 0
            expected[key] = 0
        return done
