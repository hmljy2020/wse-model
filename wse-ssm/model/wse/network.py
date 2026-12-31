"""NoC-domain local port. The host only transfers accepted packets."""

import pycircuit as ac
from wse.router import Tile, LocalFIFO, Router, Link


@ac.struct
class Port:
    valid: ac.u1
    packet: Tile
    ready: ac.u1


@ac.struct
class Result:
    accepted: ac.u1
    ejected: ac.u1
    packet: Tile


@ac.module
def Endpoint(
    p: Port,
    x: ac.u3,
    y: ac.u3,
    ni: Link,
    no: Link,
    si: Link,
    so: Link,
    ei: Link,
    eo: Link,
    wi: Link,
    wo: Link,
) -> Result:
    tx = LocalFIFO()
    rx = LocalFIFO()
    Router(0, x, y, tx, rx, ni, no, si, so, ei, eo, wi, wo)

    @ac.rule
    def transfer() -> Result:
        push = p.valid & tx.space()
        pop = p.ready & rx.present()
        packet = p.packet
        if push:
            tx.send(p.packet)
        if pop:
            packet = rx.receive()
        return Result(accepted=push, ejected=pop, packet=packet)

    return transfer
