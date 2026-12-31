"""Materialize guest images and run one native workload on gfsim."""

from os import environ
from pathlib import Path
from subprocess import run
from time import perf_counter

from asm.blockisa import SRC, initial_data
from metrics import check_metrics
from reference import compare
from swimlanes import render

BUILD = Path(environ.get("WSE_BUILD", Path(__file__).resolve().parents[1] / "build"))


def execute(folder, paths, size, latency, jobs, four_pe, mesh_first):
    folder.mkdir(parents=True, exist_ok=True)
    for name in (
        "summary.json",
        "host.json",
        "swimlanes.json",
        "swimlanes.html",
        "output.csv",
        "noc.log",
    ):
        (folder / name).unlink(missing_ok=True)
    dumps = [folder / f"ram{i}.bin" for i in range(len(paths))]
    for i, path in enumerate(dumps):
        path.unlink(missing_ok=True)
        (folder / f"core_{i}_pmu.log").unlink(missing_ok=True)
    program = "wse-5x8" if len(paths) == 40 else "wse-3x3"
    cmd = [BUILD / "bin" / program, "--jobs", str(jobs), "--latency", str(latency)]
    if four_pe:
        cmd.append("--four-pe")
    if mesh_first:
        cmd.append("--mesh-first")
    cmd.extend(
        ["--trace", folder / "noc.log", *paths, str(SRC), str(size), folder / "ram"]
    )
    env = dict(
        environ,
        GFSIM_CORE_PMU_DIR=str(folder),
        GFSIM_CORE_PMU_REPORT="1",
        GFSIM_CORE_CHECK_QUEUES="1",
        GFSIM_CORE_CHECK_PHASE="1",
        GFSIM_CORE_CHECK_PHASE_STRICT="1",
    )
    with (folder / "events.log").open("w") as events:
        start = perf_counter()
        run(cmd, env=env, check=True, timeout=7200 if four_pe else 1800, stdout=events)
        elapsed = perf_counter() - start
    return [path.read_bytes() for path in dumps], elapsed


def simulate(
    args, case, images, tiles, ops, *, payload=None, four_pe=False, descriptors=None
):
    folder = BUILD / "results" / f"latency-{args.latency}" / case
    directory = folder / "elf"
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for i, image in enumerate(images):
        path = directory / f"core{i:02}.elf"
        path.write_bytes(image)
        paths.append(path)
    data = [initial_data(image) for image in images]
    count = len(paths)
    expected = tiles if descriptors is None else descriptors

    def run_once(out, jobs, mesh_first=False):
        dumps, elapsed = execute(
            out, paths, len(data[0]), args.latency, jobs, four_pe, mesh_first
        )
        stats = check_metrics(
            out,
            count,
            args.latency,
            tiles,
            payload or tiles * 1024,
            ops,
            four_pe,
            jobs,
            elapsed,
        )
        render(out, stats)
        for key in ("descriptors", "arrivals"):
            if stats[key] != expected:
                raise AssertionError(f"expected {expected} {key}, got {stats[key]}")
        return dumps, stats

    print(f"Results in {folder}", flush=True)
    received, stats = run_once(folder, args.jobs)
    if args.check_serial:
        serial = folder / "serial"
        reference, counters = run_once(serial, 1, mesh_first=True)
        for i in range(count):
            compare(i, received[i], reference[i])
        if (
            stats != counters
            or (folder / "noc.log").read_bytes() != (serial / "noc.log").read_bytes()
        ):
            raise AssertionError(f"{case}: counters or NoC events differ from serial")
        print(f"PASS {case} matches serial", flush=True)
    return data, received, folder / "output.csv"
