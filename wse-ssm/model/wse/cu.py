"""WSE command admission, subscription, wait and response arbitration."""

# ruff: noqa: F823, F841 -- pyCircuit rules update captured registers.
import pycircuit as ac
from wse.isa import SUBSCRIBE, WAIT, WAIT_ANY, BSP, WRITE_NOTIFY
from wse.bsp import slot_bit
from wse.ssa import SSA
from wse.sha import SHA, Subscription
from wse.command import Command, Response, reply
from wse.dma import SubmissionQueue


@ac.struct
class WaitEntry:
    op: ac.u4
    tag: ac.u8
    mask: ac.u4
    slot: ac.u3


@ac.struct
class Control:
    accepted: ac.u1
    bsp_ready: ac.u8
    pending: ac.u4
    events: ac.u4
    armed: ac.u4
    dma: ac.u8
    issue: ac.u4
    wake: ac.u1
    busy: ac.u1


@ac.module
def CU(cmd: Command, start: ac.u8, sq: SubmissionQueue) -> Control:
    commands = ac.queue[Command](depth=4, ready_policy="local_occupancy")
    responses = ac.queue[Response](depth=4, ready_policy="local_occupancy")
    arrivals = ac.queue[ac.u2](depth=4, ready_policy="local_occupancy")
    ssa = SSA()
    sha = SHA(ssa)
    registering: ac.u4 = 0

    # One waiter per thread. Removing it from the command FIFO allows
    # other threads to submit while its event or barrier is pending.
    waits: ac.table[4, WaitEntry] = WaitEntry()
    pending: ac.u4 = 0
    rr: ac.u2 = 0
    bsp: ac.u8 = 0
    released: ac.u8 = 0
    one: ac.u4 = 1

    @ac.method
    def notify(counter: ac.u2) -> None:
        arrivals.push(counter)

    @ac.method
    def has_response() -> ac.u1:
        return responses.valid

    @ac.method
    def respond() -> Response:
        return responses.pop()

    @ac.rule
    def control() -> Control:
        # Reserve before acknowledging a POST. At most one registration
        # per counter can be between acceptance and issue.
        accepted = (cmd.op != 0) & commands.ready
        if cmd.op == SUBSCRIBE:
            accepted = accepted & ~registering[cmd.counter]
            if accepted:
                assert sha.CanSubscribe(cmd.counter), "counter armed"
                ssa.Reserve(cmd.spr)
                registering = registering | (one << cmd.counter)
        if accepted:
            commands.push(cmd)

        # Notifications precede the wait lookup and Subscribe in the same
        # atomic rule. A late subscription observes the updated count.
        if arrivals.valid:
            counter = arrivals.pop()
            sha.notify(counter)
        released = released | (start & bsp)
        bsp = bsp & ~start
        ready = ssa.Ready()
        w = waits[rr]
        winner, hit = ac.priority_encode(ready & w.mask, order="low")
        barrier = w.op == BSP
        wake = (
            pending[rr]
            & ((barrier & released[w.slot]) | (~barrier & hit))
            & responses.ready
        )

        # Wake and ordinary issue share one response write port.
        issue: ac.u4 = 0
        if wake:
            value: ac.u64 = 0
            if barrier:
                released = released & ~slot_bit(w.slot)
            else:
                value = winner
                ssa.Consume(winner)
            responses.push(Response(op=w.op, tag=w.tag, tid=rr, result=value))
            pending = pending & ~(one << rr)
        elif commands.valid & responses.ready:
            q = commands.pop()
            issue = q.op
            if q.op == SUBSCRIBE:
                registering = registering & ~(one << q.counter)
                slot = Subscription(target=q.target, spr=q.spr)
                satisfied = sha.Subscribe(q.counter, slot)
                if satisfied:
                    ssa.Notify(q.spr)
            elif q.op == WRITE_NOTIFY:
                result: ac.u64 = 0xFFFFFFFFFFFFFFFF
                full = sq.full()
                if ~full:
                    result = sq.submit(q)
                responses.push(reply(q, result))
            else:
                assert ~pending[q.tid], "duplicate wait"
                mask = q.mask if q.op == WAIT_ANY else one << q.spr
                waits[q.tid] = WaitEntry(op=q.op, tag=q.tag, mask=mask, slot=q.slot)
                pending = pending | (one << q.tid)
                if q.op == BSP:
                    bsp = bsp | slot_bit(q.slot)
                else:
                    assert (q.op == WAIT) | (q.op == WAIT_ANY), "invalid command"
        rr = rr + 1
        events = ssa.Ready()
        armed = ssa.Reserved()
        active = sq.active()
        return Control(
            accepted=accepted,
            bsp_ready=bsp,
            pending=pending,
            events=events,
            armed=armed,
            dma=active,
            issue=issue,
            wake=wake,
            busy=commands.valid
            | responses.valid
            | arrivals.valid
            | accepted
            | (active != 0),
        )

    return control
