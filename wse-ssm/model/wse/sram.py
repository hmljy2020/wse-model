"""Four 128-byte interleaved banks in the Core clock domain."""

# ruff: noqa: F823, F841 -- pyCircuit rules update captured registers.
import pycircuit as ac
from wse.router import Tile, idle_tile
from wse.isa import bit_offset
from wse.ni import WRITE

# Grants are a bit mask. The four requesters may all win in one cycle.
H = 1
V = 2
RX = 4
DMA = 8


def bank_mask(addr: ac.u27, count: ac.u11) -> ac.u4:
    # Inclusive range of banks touched inside one 512-byte stripe.
    mask: ac.u4 = 15
    offset: ac.u11 = addr[0:9]
    end = offset + count - 1
    return (mask << addr[7:9]) & (mask >> ~end[7:9])


def demand(addr: ac.u27, count: ac.u11) -> ac.u4:
    # A split owns successive access slots until its final stripe.
    offset: ac.u11 = addr[0:9]
    banks = bank_mask(addr, count)
    if offset + count > 512:
        banks = 15
    return banks


@ac.module
def Arbiter():
    turn: ac.u2 = 0

    @ac.method
    def grant(h: ac.u4, v: ac.u4, rx: ac.u4, dma: ac.u4) -> ac.u4:
        # Give the first eligible port round-robin priority, including
        # requests for several banks. Then fill any disjoint free slots.
        choices: ac.u4 = 0
        if h != 0:
            choices = choices | H
        if v != 0:
            choices = choices | V
        if rx != 0:
            choices = choices | RX
        if dma != 0:
            choices = choices | DMA
        twice: ac.u8 = choices
        bits = (twice | (twice << 4)) >> turn
        delta, valid = ac.priority_encode(bits[0:4], order="low")
        grants: ac.u4 = 0
        if valid:
            pick = turn + delta
            turn = pick + 1
            one: ac.u4 = 1
            grants = one << pick
            used = h
            if pick == 1:
                used = v
            elif pick == 2:
                used = rx
            elif pick == 3:
                used = dma
            if (h != 0) & ((h & used) == 0):
                grants = grants | H
                used = used | h
            if (v != 0) & ((v & used) == 0):
                grants = grants | V
                used = used | v
            if (rx != 0) & ((rx & used) == 0):
                grants = grants | RX
                used = used | rx
            if (dma != 0) & ((dma & used) == 0):
                grants = grants | DMA
        return grants


@ac.struct
class Beat:
    packet: Tile
    addr: ac.u27
    used: ac.u11
    count: ac.u11
    banks: ac.u4
    read: ac.u1
    more: ac.u1


def beat_at(t: Tile, addr: ac.u27, used: ac.u11, read: ac.u1) -> Beat:
    offset: ac.u11 = addr[0:9]
    width: ac.u11 = 512
    space = width - offset
    left = t.length - used
    n = left if left < space else space
    return Beat(
        packet=t,
        addr=addr,
        used=used,
        count=n,
        banks=bank_mask(addr, n),
        read=read,
        more=left > space,
    )


@ac.struct
class Stripe:
    row: ac.u18
    banks: ac.u4
    read: ac.u1
    data: ac.bits[4096]
    mask: ac.bits[512]


def route(b: Beat) -> Stripe:
    s = Stripe()
    s.row = b.addr[9:27]
    s.banks = b.banks
    s.read = b.read
    if (b.count != 0) & ~b.read:
        one: ac.bits[512] = 1
        mask = (one << b.count) - one
        if b.packet.kind == WRITE:
            enables: ac.bits[512] = b.packet.enables
            mask = mask & (enables >> b.used)
        offset = b.addr[0:9]
        s.mask = mask << offset
        data = b.packet.data >> bit_offset(b.used)
        s.data = data[0:4096] << bit_offset(offset)
    return s


@ac.module
def Bank():
    # 204800 x 128 B = 25 MiB. Row indices are independent across banks.
    ram = ac.sync_mem[ac.bits[1024]](depth=204800)
    pending: ac.u1 = 0

    @ac.method
    def access(
        index: ac.u2, h: Stripe, v: Stripe, rx: Stripe, dma: Stripe
    ) -> ac.bits[1024]:
        # result() is guarded by the preceding synchronous read.
        result: ac.bits[1024] = 0
        if pending:
            result = ram.result()
        pending = 0
        selected = h
        if v.banks[index]:
            selected = v
        elif rx.banks[index]:
            selected = rx
        elif dma.banks[index]:
            selected = dma
        if selected.banks[index]:
            if selected.read:
                ram.request(selected.row)
                pending = 1
            else:
                pos: ac.u12 = index
                data = selected.data >> (pos << 10)
                mask = selected.mask >> (pos << 7)
                ram.write(selected.row, data[0:1024], mask=mask[0:128])
        return result


@ac.module
def Pipeline():
    # One ordered pipeline per requester. A zero length denotes a bubble.
    access: Beat = Beat()
    capture: Beat = Beat()
    finish: Tile = idle_tile()
    partial: ac.bits[8192] = 0

    @ac.method
    def busy() -> ac.u1:
        return (access.count != 0) | (capture.count != 0) | (finish.length != 0)

    @ac.method
    def current() -> Beat:
        return access

    @ac.method
    def retire() -> Tile:
        return finish

    @ac.method
    def advance(bus: ac.bits[4096]) -> None:
        prev = capture
        finish = idle_tile()
        if prev.count != 0:
            t = prev.packet
            if prev.read:
                # Only this request's bytes may enter the assembled packet.
                one: ac.bits[4096] = 1
                mask = (one << bit_offset(prev.count)) - one
                data: ac.bits[8192] = (bus >> bit_offset(prev.addr[0:9])) & mask
                if prev.used != 0:
                    data = partial | (data << bit_offset(prev.used))
                if prev.more:
                    partial = data
                else:
                    t.data = data
            if ~prev.more:
                finish = t

        b = access
        capture = b
        access = Beat()
        if b.more:
            step: ac.u27 = b.count
            access = beat_at(b.packet, b.addr + step, b.used + b.count, b.read)

    @ac.method
    def start(t: Tile, addr: ac.u27, read: ac.u1) -> None:
        size: ac.u27 = t.length
        assert addr + size <= 104857600, "SRAM range"
        access = beat_at(t, addr, 0, read)


@ac.struct
class Activity:
    reads: ac.u4
    writes: ac.u4
    replay: ac.u1
    rx: Beat


@ac.module
def SramController(h: Pipeline, v: Pipeline, rx: Pipeline, dma: Pipeline):
    bank0 = Bank()
    bank1 = Bank()
    bank2 = Bank()
    bank3 = Bank()

    @ac.method
    def advance() -> Activity:
        a = h.current()
        b = v.current()
        c = rx.current()
        d = dma.current()
        assert (a.banks & b.banks) == 0, "H/V bank conflict"
        assert ((a.banks | b.banks) & c.banks) == 0, "RX bank conflict"
        assert ((a.banks | b.banks | c.banks) & d.banks) == 0, "DMA bank conflict"
        ah = route(a)
        av = route(b)
        ar = route(c)
        ad = route(d)
        q0 = bank0.access(0, ah, av, ar, ad)
        q1 = bank1.access(1, ah, av, ar, ad)
        q2 = bank2.access(2, ah, av, ar, ad)
        q3 = bank3.access(3, ah, av, ar, ad)
        bus = ac.concat(q3, q2, q1, q0)
        h.advance(bus)
        v.advance(bus)
        rx.advance(bus)
        dma.advance(bus)
        reads = d.banks
        if a.read:
            reads = reads | a.banks
        if b.read:
            reads = reads | b.banks
        if c.read:
            reads = reads | c.banks
        active = a.banks | b.banks | c.banks | d.banks
        return Activity(
            reads=reads,
            writes=active & ~reads,
            replay=a.more | b.more | c.more | d.more,
            rx=c,
        )
