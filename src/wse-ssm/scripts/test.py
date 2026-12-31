"""Run a native WSE workload and verify all communication and SRAM results."""

from argparse import ArgumentParser

from asm import exchange, ffn, ffn_fp8, kv, mla, ring, roundtrip
import reference
from runner import simulate


def kv_ops(i):
    # Each PE loads X and W, computes one product and stores it.
    # A parent also loads its partial and each child, then stores the sum.
    children = min(2, max(0, 40 - 2 * i - 1))
    extra = children + 2 if children else 0
    return 4, 4 * children, 4 * (3 + extra)


def main():
    parser = ArgumentParser(description=__doc__)
    workload = parser.add_mutually_exclusive_group()
    workload.add_argument(
        "--roundtrip", action="store_true", help="65 B and 1024 B round trips (default)"
    )
    workload.add_argument("--exchange", type=int, choices=(2, 9, 40))
    workload.add_argument(
        "--warm-inbox", action="store_true", help="probe cached inbox visibility"
    )
    workload.add_argument("--ring", action="store_true")
    workload.add_argument("--ffn", action="store_true")
    workload.add_argument(
        "--ffn-fp8", action="store_true", help="40-core E4M3 FFN, 1280 -> 5120 -> 1280"
    )
    workload.add_argument(
        "--mla",
        nargs="?",
        const="tree",
        choices=("tree", "overlap", "ring"),
        help="40-core DeepSeek-V3 wkv_a projection (default: tree)",
    )
    workload.add_argument(
        "--mla-serial", action="store_true", help="wait before the next MLA matmul"
    )
    workload.add_argument("--kv", action="store_true", help="40-core KV projection")
    parser.add_argument(
        "--mesh-5x8", action="store_true", help="use 40 cores for FFN or Ring"
    )
    parser.add_argument(
        "--large", action="store_true", help="one 16 KiB descriptor per KV edge"
    )
    parser.add_argument(
        "-j", "--jobs", type=int, default=1, help="host threads for SSM"
    )
    parser.add_argument(
        "--latency", type=int, default=2, help="H/V latency in core cycles"
    )
    parser.add_argument(
        "--check-serial",
        action="store_true",
        help="compare against serial execution with reversed clock evaluation order",
    )
    args = parser.parse_args()
    if args.large and not args.kv:
        parser.error("--large requires --kv")
    if args.mesh_5x8 and not (args.ffn or args.ring):
        parser.error("--mesh-5x8 applies to --ffn or --ring")
    if args.jobs < 1 or args.latency < 1:
        parser.error("--jobs and --latency must be positive")

    rows, cols = (5, 8) if args.mesh_5x8 else (3, 3)
    count = rows * cols
    if args.mla or args.mla_serial:
        schedule = "serial" if args.mla_serial else args.mla
        rotations = {"tree": 0, "overlap": 1, "ring": 6, "serial": 6}[schedule]
        edges = 8 * rotations + 7
        data, received, result = simulate(
            args,
            "mla" if schedule == "ring" else f"mla-{schedule}",
            mla.images(schedule),
            edges * (4 * 8 + 4),
            lambda node: mla.ops(node, schedule),
            descriptors=5 * edges,
        )
        reference.mla(data, received, result, rotations)
    elif args.kv:
        case = "kv-40-large" if args.large else "kv-40"
        data, received, result = simulate(
            args,
            case,
            kv.images(large=args.large),
            624,
            kv_ops,
            four_pe=True,
            descriptors=39 if args.large else 624,
        )
        reference.kv(data, received, result)
    elif args.ffn_fp8:
        sends = (ffn_fp8.NODES - 1) * ffn_fp8.PANELS
        data, received, result = simulate(
            args,
            "ffn-fp8-40",
            ffn_fp8.images(),
            sends * (ffn_fp8.TILE // 1024),
            ffn_fp8.ops,
            descriptors=sends,
        )
        reference.ffn_fp8(data, received, result)
    elif args.ffn:
        rounds = rows + cols - 2
        ops = (2, 1 + rounds, 7 + 3 * rounds)
        data, received, result = simulate(
            args, f"ffn-{count}", ffn.images(rows, cols), count * rounds, ops
        )
        reference.ffn(data, received, rows, cols, result)
    elif args.ring:
        stride = 19 if count == 40 else 4
        rounds = count - 1
        data, received, _ = simulate(
            args,
            f"ring-{count}",
            ring.images(count, stride),
            count * rounds,
            (1, rounds, 3 * count),
        )
        reference.ring(data, received, stride)
    elif args.exchange or args.warm_inbox:
        count = args.exchange or 2
        warm = args.warm_inbox
        case = "warm-inbox" if warm else f"exchange-{count}"
        data, received, _ = simulate(
            args,
            case,
            exchange.images(count, warm=warm),
            4 * count,
            (0, 0, 24 if warm else 16),
            four_pe=True,
        )
        reference.exchange(data, received)
    else:
        for length in (65, 1024):
            data, received, _ = simulate(
                args,
                f"roundtrip-{length}",
                roundtrip.images(length),
                2,
                (0, 0, 0),
                payload=length + 4,
            )
            reference.roundtrip(data, received, length)


if __name__ == "__main__":
    main()
