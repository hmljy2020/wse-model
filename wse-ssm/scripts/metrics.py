"""Cross-check the mesh event log with each SSM timing core's PMU."""

from json import dumps


def fields(line):
    return {
        key: int(value) for key, value in (item.split("=") for item in line.split())
    }


def pmu(path):
    counts = {}
    for line in path.read_text().splitlines():
        key, _, value = line.partition(":")
        key = key.strip(" .|-")
        if value.strip().isdigit():
            counts[key] = int(value)
        elif key.endswith(" CUBE ExecCycles/TileOp"):
            counts[key] = float(value)
    return counts


def check_metrics(folder, count, latency, tiles, payload, ops, four_pe, jobs, elapsed):
    cores = []
    threads = [[] for _ in range(count)]
    host = dict(jobs=min(count, jobs or 1), wall_seconds=elapsed)
    summary = {}
    for line in (folder / "events.log").read_text().splitlines():
        if line.startswith("host_us="):
            host.update(fields(line))
        elif line.startswith("ticks="):
            counters, _, steps = line.partition(" steps=")
            summary = fields(counters)
            summary["steps"] = list(map(int, steps.split(",")))
        elif line.startswith("core="):
            cores.append(fields(line))
        elif line.startswith("node="):
            thread = fields(line)
            threads[thread.pop("node")].append(thread)
    if (summary["tiles"], summary["payload_bytes"]) != (tiles, payload):
        raise AssertionError(f"unexpected NoC traffic in {folder}")
    if len(cores) != count:
        raise AssertionError("missing core statistics")

    summary.update(backend="gfsim_core", cores=cores)
    for i, core in enumerate(cores):
        counters = pmu(folder / f"core_{i}_pmu.log")
        if (
            core["core"] != i
            or counters["wrapper_accepted"] != core["reads"] + core["writes"]
            or counters["wrapper_retired"] != core["replies"]
            or counters["wrapper_outstanding"]
            or counters["wrapper_faults"]
        ):
            raise AssertionError(f"core {i}: H/V requests did not drain cleanly")
        measured = []
        for unit in ("Cube", "Vector", "TLSU"):
            value = counters[f"{unit} Execute Tileop Counter"]
            core[unit.lower()] = value
            measured.append(value)
        expected = ops(i) if callable(ops) else ops
        if tuple(measured) != expected:
            raise AssertionError(
                f"core {i}: measured {measured}, expected {expected} tile ops"
            )
        if four_pe:
            if (
                not all(t["insts"] and t["blocks"] for t in threads[i])
                or sorted(t["pe"] for t in threads[i]) != list(range(4))
                or any(
                    sum(t[key] for t in threads[i]) != core[key]
                    for key in ("insts", "blocks")
                )
            ):
                raise AssertionError(f"core {i}: missing thread retirement")
            core["threads"] = threads[i]
            if not expected[0]:
                continue  # A scalar-only SPMD program has no Cube work.
            # Hardware threads can share a physical Cube. Report overlap
            # independently of the guest's numerical correctness.
            cycles = [counters[f"PE{p} CUBE ExecCycles/TileOp"] for p in range(4)]
            active = counters["Cube Active Wall Cycles (union)"]
            busy = counters["Cube Busy Resource-Cycles (PE-summed)"]
            if not 0 < active <= busy <= 4 * active:
                raise AssertionError(f"core {i}: inconsistent Cube PMU")
            core.update(
                cube_cycles_per_op=cycles,
                cube_active_cycles=active,
                cube_busy_pe_cycles=busy,
                cube_overlap=busy > active,
            )
    for key in ("arrivals", "commands", "descriptors"):
        summary[key] = sum(core[key] for core in cores)
    summary["latency_core_cycles"] = latency
    ns_per_tick = 1e9 / (summary["core_period"] * summary["core_hz"])
    summary["simulated_ns"] = summary["ticks"] * ns_per_tick
    for core in cores:
        core["ipc"] = core["insts"] / core["cycles"]
        if core["replies"]:
            core["mean_memory_ns"] = (
                core["memory_ticks"] * ns_per_tick / core["replies"]
            )
    for name, data in (("summary", summary), ("host", host)):
        (folder / f"{name}.json").write_text(dumps(data, indent=2) + "\n")
    print(
        f"{folder.name}: {summary['core_cycles']} core cycles, {summary['noc_cycles']} NoC cycles, "
        f"{tiles} tiles, {payload} B, {sum(c['insts'] for c in cores)} retired instructions",
        flush=True,
    )
    return summary
