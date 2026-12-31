"""Build the single-clock pyCircuit models and their host bindings."""

from pathlib import Path
import argparse
import subprocess
import sys

from bindings import bind, ports
from topology import topology

ROOT = Path(__file__).resolve().parents[1]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("build", type=Path)
    p.add_argument("target", choices=["node", "mesh", "barrier"])
    p.add_argument("shape")
    p.add_argument("sources", nargs="+", type=Path)
    args = p.parse_args()
    name = args.target
    rows, cols = map(int, args.shape.split("x"))
    build = args.build.resolve()
    out = build / "rtl" / (name if name == "node" else f"{name}-{args.shape}")
    out.mkdir(parents=True, exist_ok=True)
    tool = build / "sdk/bin/pycircuit"
    units = []

    def unit(src):
        key = src.stem
        includes = [v for u in units for v in ("-I", u)]
        subprocess.run(
            [
                tool,
                "compile",
                "-c",
                src,
                "--source-root",
                src.parent,
                "--package-prefix",
                "wse",
                *includes,
                "-o",
                out / key,
                "--replace",
            ],
            check=True,
        )
        units.append(out / key)

    for src in args.sources:
        unit(src.resolve())
    if name != "node":
        src = out / f"{name}.py"
        src.write_text(topology(rows, cols, name == "barrier"))
        unit(src.resolve())
        ports(out, name, rows, cols)
    top = {"node": "NodeDUT", "mesh": "MeshDUT", "barrier": "BspDUT"}[name]
    subprocess.run(
        [
            tool,
            "link",
            *units,
            "--top",
            f"wse.{name}.{top}",
            "--target",
            "gfir",
            "-o",
            out / "gfir",
            "--replace",
        ],
        check=True,
    )
    with (out / "cpp.json").open("w") as stream:
        subprocess.run(
            [
                str(tool) + "-emit",
                out / "gfir/design.gfir.mlir",
                "--input-stage",
                "gfir",
                "--target",
                "cpp",
            ],
            stdout=stream,
            check=True,
        )
    subprocess.run(
        [
            sys.executable,
            ROOT
            / "external/pyCircuit/tests/compiler/lit/CodeGen/Inputs/unpack_bundle.py",
            out / "cpp.json",
            out / "cpp",
        ],
        check=True,
    )
    bind(out / "cpp", name)


if __name__ == "__main__":
    main()
