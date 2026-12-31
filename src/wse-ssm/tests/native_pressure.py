"""Drive the native SQ-full response and retry loop through real gfsim."""

# ruff: noqa: E402 -- import the workload assembler from scripts.
import os
import sys
from pathlib import Path
from struct import pack
from subprocess import run

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "scripts"))
from asm.blockisa import BSP, SEND, SRC, SUBSCRIBE, WAIT, block, elf, load_constant, swi
from asm.native import command
from asm.blockisa import finish

out = Path(os.environ.get("WSE_BUILD", root / "build"))
folder = out / "pressure"
folder.mkdir(exist_ok=True)
width = 8192
size = 9 * width
payload = bytes((i * 43 + i // width + 1) % 256 for i in range(size))
producer = b""
for i in range(9):
    offset = SRC + width * i
    producer += command(SEND, src=offset, dst=offset, peer=1, length=width, counter=0)
producer += block(*load_constant(7, SRC + size), swi(2, 7))
consumer = command(SUBSCRIBE, counter=0, target=9, spr=0) + command(WAIT, spr=0)
finish = command(BSP, slot=0) + finish()
paths = [folder / "send.elf", folder / "receive.elf"]
paths[0].write_bytes(elf(producer + finish, payload + bytes(4)))
paths[1].write_bytes(elf(consumer + finish, bytes(size + 4)))
log = folder / "noc.log"
result = run(
    [
        out / "bin/wse-3x3",
        "--nodes",
        "2",
        "--bridge-depth",
        "1",
        "--noc-hz",
        "500000000",
        "--limit",
        "15000",
        "--trace",
        log,
        *paths,
        str(SRC),
        str(size + 4),
        folder / "ram",
    ],
    env=dict(
        os.environ,
        GFSIM_CORE_PMU_REPORT="0",
        GFSIM_CORE_CHECK_PHASE="1",
        GFSIM_CORE_CHECK_PHASE_STRICT="1",
    ),
    text=True,
    capture_output=True,
    timeout=90,
)
if result.returncode:
    raise RuntimeError(result.stderr + result.stdout[-1000:])
lines = log.read_text().splitlines()
results = [
    int(line.split()[3].split("=")[1]) for line in lines if " complete=9 " in line
]
failure = (1 << 64) - 1
assert failure in results, "SQ pressure not reached"
assert [x for x in results if x != failure] == list(range(9)), results
assert sum(" arrival=" in row for row in lines) == 9
assert sum(" ack=" in row for row in lines) == 9
assert (folder / "ram0.bin").read_bytes() == payload + pack("<I", 8)
assert (folder / "ram1.bin").read_bytes() == payload + bytes(4)
print("PASS native TransID writeback, full SQ, retry and exactly nine transfers")
