"""Sync Subscribe Agent managing four local SPR completion events."""

# ruff: noqa: F823, N802 -- captured state and WSE module name.
import pycircuit as ac


@ac.module
def SSA():
    reserved: ac.u4 = 0
    requested: ac.u4 = 0
    completed: ac.u4 = 0
    one: ac.u4 = 1

    # One outstanding request per SPR makes a single phase bit sufficient.
    @ac.method
    def Reserve(index: ac.u2) -> None:
        assert ~reserved[index], "SPR in use"
        bit = one << index
        reserved = reserved | bit
        requested = requested ^ bit

    @ac.method
    def Notify(index: ac.u2) -> None:
        completed = completed ^ (one << index)

    @ac.method
    def Ready() -> ac.u4:
        return reserved & ~(requested ^ completed)

    @ac.method
    def Reserved() -> ac.u4:
        return reserved

    @ac.method
    def Consume(index: ac.u2) -> None:
        reserved = reserved & ~(one << index)
