"""Core-clock endpoint. Compose the CU, DMA engines, network port and SRAM."""

import pycircuit as ac
from wse.sram import Arbiter, Pipeline, SramController, demand, H, V, RX, DMA
from wse.command import Command, Response
from wse.cu import CU, Control
from wse.dma import SubmissionQueue, TxEngine, RxEngine, idle_fragment
from wse.ni import (
    NetworkInterface,
    address,
    response,
    local,
    PUSH,
    READ,
    DATA,
    WRITE_ACK,
    DMA_ACK,
)
from wse.router import Tile


@ac.struct
class Inputs:
    node: ac.u32
    wide: ac.u1
    cmd: Command
    start: ac.u8
    take: ac.u1
    h: Tile
    v: Tile
    incoming: Tile
    tx_ready: ac.u1


@ac.struct
class Outputs:
    packet: Tile
    completion: Response


@ac.struct
class Status:
    grants: ac.u4
    bank_reads: ac.u4
    bank_writes: ac.u4
    reply_h: Tile
    reply_v: Tile
    rx_bytes: ac.u11
    dst: ac.u27
    incoming: ac.u1
    arrival: ac.u1
    dma: ac.u1
    txn: ac.u32
    source_txn: ac.u32
    arrival_txn: ac.u32
    busy: ac.u1


@ac.module
def NodeDUT(p: Inputs) -> tuple[Control, Outputs, Status]:
    sq = SubmissionQueue()
    cu, control = CU(p.cmd, p.start, sq)
    tx = TxEngine(sq)
    rx = RxEngine()
    ni = NetworkInterface()
    arbiter = Arbiter()
    h = Pipeline()
    v = Pipeline()
    receive = Pipeline()
    source = Pipeline()
    memory = SramController(h, v, receive, source)

    @ac.rule
    def output() -> Outputs:
        # Command replies and network traffic have independent backpressure.
        result = Outputs()
        if p.tx_ready:
            result.packet = ni.transmit()
        waiting = cu.has_response()
        if p.take & waiting:
            result.completion = cu.respond()
        return result

    @ac.rule
    def service() -> Status:
        status = Status()
        status.busy = h.busy() | v.busy() | receive.busy() | source.busy() | ni.busy()
        status.reply_h = response(h.retire())
        status.reply_v = response(v.retire())
        outgoing = source.retire()
        t = receive.retire()
        activity = memory.advance()
        status.bank_reads = activity.reads
        status.bank_writes = activity.writes
        status.rx_bytes = activity.rx.count
        status.dst = activity.rx.addr
        status.txn = activity.rx.packet.txn
        status.incoming = (activity.rx.count != 0) & (activity.rx.packet.kind == PUSH)

        # Only the RX pipeline generates network replies or notifications.
        if t.length != 0:
            if t.kind == PUSH:
                complete = rx.committed(t)
                if complete:
                    cu.notify(t.counter)
                    status.arrival = 1
                    status.arrival_txn = t.txn
                    ack = address(t, t.source, p.wide)
                    ack.kind = DMA_ACK
                    ack.length = 1
                    ni.respond(ack)
                else:
                    ni.cancel_reply()
            else:
                ni.respond(address(response(t), t.source, p.wide))

        if ~activity.replay:
            space = ni.space()
            h_local = local(p.h, p.node, p.wide)
            v_local = local(p.v, p.node, p.wide)
            h_valid = p.h.length != 0
            v_valid = p.v.length != 0
            incoming = ni.can_receive(p.incoming)
            returning = (p.incoming.kind == DATA) | (p.incoming.kind == WRITE_ACK)

            # Bypass packets use the shared TX or reply path, so issue
            # them alone. Give a waiting bypass a gap in retiring traffic.
            replying = (status.reply_h.length != 0) | (status.reply_v.length != 0)
            wait_reply = incoming & returning & replying
            sending = outgoing.length != 0
            wait_tx = ((h_valid & ~h_local) | (v_valid & ~v_local)) & sending
            bypass = space & ~sending
            hm: ac.u4 = 0
            vm: ac.u4 = 0
            rm: ac.u4 = 0
            dm: ac.u4 = 0
            if h_valid & (~wait_reply if h_local else bypass):
                hm = demand(p.h.dst, p.h.length) if h_local else 15
            if v_valid & (~wait_reply if v_local else bypass):
                vm = demand(p.v.dst, p.v.length) if v_local else 15
            if incoming & ~wait_reply:
                rm = (
                    15
                    if p.incoming.kind >= DATA
                    else demand(p.incoming.dst, p.incoming.length)
                )
            piece = idle_fragment()
            dma_valid = sq.valid()
            if dma_valid & space & ~wait_tx:
                piece = tx.preview(p.node)
                dm = demand(piece.src, piece.packet.length)
            grants = arbiter.grant(hm, vm, rm, dm)
            status.grants = grants
            if (grants & DMA) != 0:
                tx.consume(piece)
                ni.reserve_tx()
                source.start(piece.packet, piece.src, 1)
                status.dma = 1
                status.source_txn = piece.packet.txn
            if (grants & RX) != 0:
                packet = p.incoming
                if packet.kind == DMA_ACK:
                    sq.ack(packet.txn)
                elif packet.kind >= DATA:
                    if packet.dst[7]:
                        status.reply_v = packet
                    else:
                        status.reply_h = packet
                else:
                    ni.reserve_reply()
                    receive.start(packet, packet.dst, packet.kind == READ)
            if ((grants & H) != 0) & h_local:
                h.start(p.h, p.h.dst, p.h.kind == READ)
            if ((grants & V) != 0) & v_local:
                v.start(p.v, p.v.dst, p.v.kind == READ)
            if (((grants & H) != 0) & ~h_local) | (((grants & V) != 0) & ~v_local):
                ni.reserve_tx()
                outgoing = p.h if (grants & H) != 0 else p.v
        if outgoing.length != 0:
            ni.send(outgoing)
        return status

    return control, output, service
