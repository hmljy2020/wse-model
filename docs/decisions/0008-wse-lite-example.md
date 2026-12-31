# 0008. WSE-Lite communication example

- **Status** proposed
- **Date** 2026-12-24
- **Design sources** [System whitepaper](../design/wse-system-architecture-whitepaper.md) §§3.3, 4.5–4.7 and 5.1
- **Code** `src/pycircuit/wse_lite/model/` and `src/pycircuit/wse_lite/scripts/`

## Context

A small executable example lets us observe when a consumer can resume after
a multi-hop transfer. The whitepaper leaves the physical mesh mapping and
local SRAM organization open. The Calendar baseline has its own topology,
encoding and scheduling contracts.

## Decision

Keep WSE-Lite as a separate pyCircuit example. Its 3×3 and 5×8 meshes, 100 MiB per
node, 1024-byte SRAM rows and 64 payload bytes per link cycle are explicit
experiment settings. Each router rotates over five inputs. A consumer counts
a Tile once when the final write commits. Programs wait for required data
before halting.

The example exposes eight BSP slots to JSON programs. Each slot has a fixed
group of cores. Once every member arrives, the group advances together on
the next cycle. Routing and writeback continue while cores wait. Programs
use Subscribe and Wait to establish data readiness separately. These slots
and the one-cycle release are example settings. Calendar keeps its internal
synchronization and physical timing assumptions.

## Consequences

The example uses a single clock, XY routing and local notification counters.
It does not implement Calendar schedules, TLSU authorization, clock-domain
crossings or system-wide drain. Its results leave Q1, Q8, Q16 and the
Calendar open items unchanged. The existing Python package, ACIR model and
golden vectors remain authoritative for the baseline.

## References

- [SuperscalarNPU whitepaper decision](0007-superscalarnpu-whitepaper.md)
- [Calendar scheme](../design/wse-calendar-scheme.md) §§1.8 and 6.3
- `src/pycircuit/wse_lite/docs/spec.md` describes the example contract and workload checks.
