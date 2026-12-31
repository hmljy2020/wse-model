"""Node network interface. Return traffic has independently reserved space."""

# ruff: noqa: F823, F841 -- pyCircuit rules update captured registers.
import pycircuit as ac
from wse.router import Tile, idle_tile

PUSH = 0
READ = 1
WRITE = 2
DATA = 3
WRITE_ACK = 4
DMA_ACK = 5


def address(t: Tile, node: ac.u32, wide: ac.u1) -> Tile:
    r = t
    r.x = node[0:3] if wide else (node % 3)[0:3]
    r.y = node[3:6] if wide else (node // 3)[0:3]
    return r


def response(t: Tile) -> Tile:
    back = t
    back.kind = DATA if t.kind == READ else WRITE_ACK
    return back


def local(t: Tile, node: ac.u32, wide: ac.u1) -> ac.u1:
    here = address(t, node, wide)
    return (t.x == here.x) & (t.y == here.y)


@ac.module
def NetworkInterface():
    tx = ac.queue[Tile](depth=4, ready_policy="local_occupancy")
    replies = ac.queue[Tile](depth=8, ready_policy="local_occupancy")
    prefer_reply: ac.u1 = 1
    # Credit covers both the SRAM pipeline and the FIFO. Separate modular
    # producer and consumer counters let grant and transmit run together.
    tx_claimed: ac.u3 = 0
    tx_sent: ac.u3 = 0
    reply_claimed: ac.u4 = 0
    reply_sent: ac.u4 = 0

    @ac.method
    def busy() -> ac.u1:
        return tx.valid | replies.valid

    @ac.method
    def space() -> ac.u1:
        return (tx_claimed - tx_sent) < 4

    @ac.method
    def can_receive(t: Tile) -> ac.u1:
        return (t.length != 0) & ((t.kind >= DATA) | ((reply_claimed - reply_sent) < 8))

    @ac.method
    def reserve_tx() -> None:
        tx_claimed = tx_claimed + 1

    @ac.method
    def reserve_reply() -> None:
        reply_claimed = reply_claimed + 1

    @ac.method
    def cancel_reply() -> None:
        # A non-completing Push fragment needs no ACK.
        reply_claimed = reply_claimed - 1

    @ac.method
    def send(t: Tile) -> None:
        tx.push(t)

    @ac.method
    def respond(t: Tile) -> None:
        replies.push(t)

    @ac.method
    def transmit() -> Tile:
        selected = idle_tile()
        if replies.valid & (prefer_reply | ~tx.valid):
            selected = replies.pop()
            reply_sent = reply_sent + 1
            prefer_reply = 0
        elif tx.valid:
            selected = tx.pop()
            tx_sent = tx_sent + 1
            prefer_reply = 1
        return selected
