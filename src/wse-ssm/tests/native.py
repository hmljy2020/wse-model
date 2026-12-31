"""Four independent threads, deliberately skipped marker, no NoC traffic."""

# ruff: noqa: E402 -- import the workload assembler from scripts.
from pathlib import Path
from struct import pack
from subprocess import run
import os
import sys

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "scripts"))
from asm.blockisa import (
    SRC,
    SUBSCRIBE,
    WAIT,
    add,
    addi,
    block,
    elf,
    load_constant,
    setc_ne,
    slli,
    swi,
    thread_id,
)
from asm.native import command, instruction
from asm.blockisa import finish

out = Path(os.environ.get("WSE_BUILD", root / "build"))
folder = out / "threads"
folder.mkdir(exist_ok=True)
image = folder / "threads.elf"
# Each PE consumes its own already-ready event. A taken branch squashes a
# would-be wait for a never-signalled slot before the valid markers.
skip = command(WAIT, spr=3)
code = (
    thread_id(14)
    + block(addi(8, 0, 1))
    + block(setc_ne(8, 0), branch=12 + len(skip))
    + skip
)
code += block(addi(2, 14, 0), addi(3, 0, 0), addi(4, 14, 0)) + instruction(SUBSCRIBE)
code += block(addi(2, 14, 0)) + instruction(WAIT)
code += block(*load_constant(7, SRC), slli(15, 14, 2), add(7, 7, 15), swi(2, 7))
image.write_bytes(elf(code + finish(), b"\xff" * 16))
reference = None
for i, (freq, phase) in enumerate([(2000000000, 0), (1650000000, 0), (1000000000, 4)]):
    prefix = folder / f"dump-{i}-"
    log = folder / f"trace-{i}"
    result = run(
        [
            out / "bin/wse-3x3",
            "--four-pe",
            "--nodes",
            "1",
            "--noc-hz",
            str(freq),
            "--noc-phase",
            str(phase),
            "--trace",
            log,
            "--limit",
            "3000",
            image,
            str(SRC),
            "16",
            prefix,
        ],
        env=dict(
            os.environ,
            GFSIM_CORE_PMU_REPORT="0",
            GFSIM_CORE_CHECK_PHASE_STRICT="1",
            GFSIM_CORE_CHECK_PHASE="1",
        ),
        text=True,
        capture_output=True,
        timeout=30,
    )
    if result.returncode:
        raise RuntimeError(result.stderr + result.stdout[-1000:])
    assert Path(str(prefix) + "0.bin").read_bytes() == pack("<4I", 0, 1, 2, 3)
    summary = dict(x.split("=") for x in result.stdout.splitlines()[-1].split())
    assert summary["packets"] == "0"
    lines = log.read_text().splitlines()
    assert sum("accept=7 " in row for row in lines) == 4
    assert sum("accept=6 " in row for row in lines) == 4
    for tid in range(4):
        assert any(f"accept=7 tid={tid} " in row for row in lines)
    current = (
        summary["steps"],
        [
            (int(r.split()[0]) // int(summary["core_period"]), r.split(" ", 1)[1])
            for r in lines
        ],
    )
    if reference is not None:
        assert current == reference
    reference = current
print(
    "PASS four independent thread tags, wrong-path cancellation and NoC frequency isolation"
)
