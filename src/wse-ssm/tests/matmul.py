"""Run the first FFN product on a standalone SSM timing core with LoopbackSoc."""

import sys
from argparse import ArgumentParser
from os import environ
from pathlib import Path
from struct import pack, unpack, unpack_from
from subprocess import run

ROOT = Path(__file__).resolve().parents[1]
BUILD = Path(environ.get("WSE_BUILD", ROOT / "build"))
sys.path.insert(0, str(ROOT / "scripts"))
from asm import blockisa as isa, ffn, ffn_fp8  # noqa: E402
from reference import fp32, fp8_operands, multiply  # noqa: E402

X, UP, OUTPUT = 0x20400, 0x20800, 0x21000
TILE = 16 * 16 * 4


def inputs():
    """Use the same operand bytes as node zero of the 3x3 FFN."""
    data = isa.initial_data(ffn.images(3, 3)[0])
    return data[X - isa.SRC : UP + TILE - isa.SRC]


def program():
    code = isa.block(
        *isa.load_constant(8, X),
        *isa.load_constant(9, UP),
        *isa.load_constant(11, OUTPUT),
        isa.addi(17, 0, 64),
    )
    code += isa.tload(8) + isa.tload(9, isa.ND_TO_N8)
    code += isa.tmatmul() + isa.tstore(11, cube=True)
    # X1 = exit(93), A0 = 0. C.BSTART.SYS, ACRC1, BSTOP.
    code += isa.block(isa.addi(21, 0, 93), isa.addi(2, 0, 0))
    return code + pack("<HIII", 0x0840, 0x0010302B, 1, 0x21)


def reference(data):
    # FFN inputs are multiples of 1/8. All products and sums are exact in FP64.
    x, up = unpack("<256f", data[:TILE]), unpack("<256f", data[TILE:])
    values = [
        sum(x[i * 16 + k] * up[k * 16 + j] for k in range(16))
        for i in range(16)
        for j in range(16)
    ]
    return pack("<256f", *values)


def fp8_case():
    # Keep the runner's fixed output address. Relocate both input panels
    # above the full 8 KiB result without changing any input bytes.
    f = ffn_fp8
    image = isa.initial_data(f.images()[0])
    x, w = 0x24000, 0x25000
    a = image[: f.ACT]
    b = image[f.UP - isa.SRC : f.UP - isa.SRC + f.WEIGHT]
    data = b"\xa5" * (x - X) + a.ljust(w - x, b"\xa5") + b
    code = f.product(x, w)
    code += isa.block(*isa.load_constant(10, OUTPUT), isa.addi(17, 0, 512))
    code += isa.tstore(10, cube=True, cols=f.WIDTH) + isa.finish()
    expected = multiply(fp8_operands(a), fp8_operands(b), k=f.WIDTH, n=f.WIDTH)
    return code, data, fp32(expected)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--runner", type=Path, default=BUILD / "bin/wse-native-matmul")
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--fp8", action="store_true", help="first 16x128x128 E4M3 product"
    )
    args = parser.parse_args()
    folder = args.output or BUILD / (
        "native-matmul-fp8" if args.fp8 else "native-matmul"
    )
    folder.mkdir(parents=True, exist_ok=True)
    code, data, result = (
        folder / name for name in ("code.bin", "inputs.bin", "result.bin")
    )
    result.unlink(missing_ok=True)
    if args.fp8:
        kernel, operands, expected = fp8_case()
    else:
        operands = inputs()
        kernel, expected = program(), reference(operands)
    code.write_bytes(kernel)
    data.write_bytes(operands.ljust(OUTPUT + len(expected) - X, b"\xa5"))
    (folder / "expected.bin").write_bytes(expected)
    run(
        [args.runner, code, data, result] + (["--fp8"] if args.fp8 else []),
        env=dict(environ, GFSIM_CORE_BOOT="baremetal", GFSIM_CORE_PMU_REPORT="0"),
        check=True,
        timeout=60,
    )
    actual = result.read_bytes()
    count = len(expected) // 4
    if len(actual) != len(expected):
        raise SystemExit(f"Expected a {len(expected)} B result, got {len(actual)} B")
    wrong = [i for i in range(len(expected)) if expected[i] != actual[i]]
    if wrong:
        mismatches = len({i // 4 for i in wrong})
        first = wrong[0]
        row, col = divmod(first // 4, count // 16)
        (got,) = unpack_from("<f", actual, first & ~3)
        (want,) = unpack_from("<f", expected, first & ~3)
        raise SystemExit(
            f"FAIL {mismatches}/{count} FP32 outputs, first differing byte at {OUTPUT + first:#x}, "
            f"product[{row},{col}] got {got}, expected {want}"
        )
    print(f"PASS all {count} FP32 outputs match X @ W_up")


if __name__ == "__main__":
    main()
