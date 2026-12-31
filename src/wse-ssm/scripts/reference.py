"""Independent numerical references and full SRAM image comparisons."""

from csv import writer
from struct import iter_unpack, pack, unpack_from

from asm.blockisa import SRC

DST = 0x207FC
TILE = 1024
INBOX = 3 * TILE
HISTORY = 4 * TILE


def compare(node, actual, expected):
    if len(actual) != len(expected):
        raise AssertionError(f"core {node}: truncated SRAM dump")
    if actual != expected:
        offset = next(i for i, value in enumerate(actual) if value != expected[i])
        raise AssertionError(
            f"core {node} at {SRC + offset:#x}: got {actual[offset]:#04x}, "
            f"expected {expected[offset]:#04x}"
        )


def roundtrip(data, received, length):
    a, b = map(bytearray, data)
    a[:4] = pack("<I", 42)
    b[DST - SRC : DST - SRC + length] = a[:length]
    b[-8:-4] = pack("<I", 99)
    a[-8:] = pack("<II", 99, 3)
    compare(0, received[0], a)
    compare(1, received[1], b)
    print(f"PASS {length} B round trip, 35 + 7 + 57 = 99, WaitAny = 3", flush=True)


def exchange(data, received):
    count = len(received)
    for i, ram in enumerate(received):
        expected = bytearray(data[i])
        expected[32:64] = pack("<8I", 1, 2, 3, 4, 1, 2, 3, 4)
        expected[8192:12288] = data[i][4096:8192]
        expected[12288:20480] = data[i - 1][4096:8192] * 2
        compare(i, ram, expected)
    print(f"PASS {count} nodes, four PE copies and exchange of {4 * count} panels")


def matrix_product(data):
    # Both inputs are multiples of 1/8. Compute the reference in units of 1/64
    # with integer arithmetic, including all partial sums.
    return multiply(unpack_matrix(data, 1), unpack_matrix(data, 2))


def fp32(values, scale=64):
    return pack(f"<{len(values)}f", *(value / scale for value in values))


def ring(data, received, stride):
    count = len(received)
    products = [matrix_product(image) for image in data]
    lanes = range(16 * 16)
    total = [sum(product[j] for product in products) for j in lanes]
    for i, actual in enumerate(received):
        # Each partial sum covers this node and the preceding nodes on the ring.
        # The final inbox excludes this node's own contribution.
        expected = bytearray(data[i][:INBOX])
        expected += fp32([total[j] - products[i][j] for j in lanes])
        partial = [0] * len(lanes)
        for hop in range(count):
            incoming = products[(i - hop * stride) % count]
            partial = [partial[j] + incoming[j] for j in lanes]
            expected += fp32(partial)
        expected += b"\xa5" * TILE
        compare(i, actual, expected)
        final = HISTORY + (count - 1) * TILE
        if actual[final : final + TILE] != fp32(total):
            raise AssertionError(f"core {i} did not reduce all products")
    print(
        f"PASS {count} cores, {count - 1} rounds, {count * count * len(lanes)} FP32 results, "
        f"all cores hold the sum of all {count} matrix products",
        flush=True,
    )


def unpack_matrix(image, offset, size=256):
    values = unpack_from(f"<{size}f", image, offset * TILE)
    return [int(x * 8) for x in values]


def multiply(a, b, k=16, n=16, m=16):
    return [
        sum(a[row * k + p] * b[p * n + col] for p in range(k))
        for row in range(m)
        for col in range(n)
    ]


def ffn(data, received, rows, cols, result):
    count = rows * cols
    width = 16 * count
    rounds = rows + cols - 2
    x = unpack_matrix(data[0], 1)
    up = [unpack_matrix(image, 2) for image in data]
    down = [unpack_matrix(image, 3) for image in data]
    if any(unpack_matrix(image, 1) != x for image in data):
        raise AssertionError("different inputs across FFN shards")

    # Join columns of W_up and rows of W_down. This dense reference never
    # follows the Mesh or its reduction order. Inputs are in units of 1/8.
    w_up = [
        v for row in range(16) for part in up for v in part[row * 16 : row * 16 + 16]
    ]
    w_down = [v for part in down for v in part]
    raw = multiply(x, w_up, n=width)
    hidden = [max(v, 0) for v in raw]
    output = multiply(hidden, w_down, k=width)

    def shard(matrix, i):
        return [v for j, v in enumerate(matrix) if j // 16 % count == i]

    partials = [multiply(shard(hidden, i), down[i]) for i in range(count)]

    def total(indices):
        return [sum(partials[i][j] for i in indices) for j in range(16 * 16)]

    for i, actual in enumerate(received):
        row, col = divmod(i, cols)
        # Each sum covers a contiguous group of shards, ending here.
        # Row rounds add one previous column, column rounds a full row.
        line = [row * cols + (col - hop) % cols for hop in range(cols)]
        grid = [
            (row - hop) % rows * cols + x for hop in range(rows) for x in range(cols)
        ]
        sums = [partials[i]]
        inboxes = []
        for members, stride in ((line, 1), (grid, cols)):
            for end in range(2 * stride, len(members) + 1, stride):
                sums.append(total(members[:end]))
                inboxes.append(total(members[stride:end]))
        if sums[-1] != output:
            raise AssertionError("inconsistent dense and sharded FFN references")
        expected = bytearray(data[i][: 4 * TILE])
        expected += fp32(shard(raw, i))
        expected += fp32(shard(hidden, i))
        for values in sums + inboxes:
            expected += fp32(values, 512)
        expected += b"\xa5" * TILE
        compare(i, actual, expected)
    # Publish a real SRAM tile only after all replicas passed the comparison.
    start = (6 + rounds) * TILE
    with result.open("w", newline="") as out:
        writer(out, lineterminator="\n").writerows(
            iter_unpack("<16f", received[0][start : start + TILE])
        )
    print(
        f"PASS {count}-core FP32 FFN, 16 tokens, 16 -> {width} -> 16, "
        f"ReLU, {rounds} rounds, all outputs match dense reference",
        flush=True,
    )


def kv(data, received, result):
    count = len(received)
    partials = []
    for image in data:
        x = unpack_matrix(image, 4, 8 * 128)
        panels = []
        for pe in range(4):
            weights = unpack_matrix(image, 8 + 64 * pe, 128 * 128)
            panels.extend(multiply(x, weights, m=8, k=128, n=128))
        partials.append(panels)

    # Check the root against the sum of all K shards independent of the tree.
    total = fp32(list(map(sum, zip(*partials, strict=True))))
    partial, left, right, output = (offset * TILE for offset in (264, 280, 296, 312))
    actual = received[0][output : output + len(total)]
    if actual != total:
        wrong = sum(
            actual[i : i + 4] != total[i : i + 4] for i in range(0, len(total), 4)
        )
        raise AssertionError(f"KV projection at root: {wrong}/4096 FP32 outputs differ")
    subtrees = {}
    for i in reversed(range(count)):
        expected = bytearray(data[i])
        expected[32:64] = pack("<8I", 1, 2, 3, 4, 1, 2, 3, 4)
        expected[64:72] = pack("<II", int(2 * i + 1 < count), int(i > 0))
        expected[partial:left] = fp32(partials[i])
        terms = [partials[i]]
        for child, start in ((2 * i + 1, left), (2 * i + 2, right)):
            if child < count:
                terms.append(subtrees[child])
                expected[start : start + len(total)] = fp32(subtrees[child])
        subtrees[i] = list(map(sum, zip(*terms, strict=True)))
        if len(terms) > 1:
            expected[output : output + len(total)] = fp32(subtrees[i])
        compare(i, received[i], expected)

    # Read the actual four consecutive [8,128] SRAM panels as [8,512].
    with result.open("w", newline="") as out:
        csv = writer(out, lineterminator="\n")
        for row in range(8):
            csv.writerow(
                value
                for pe in range(4)
                for value in unpack_from(
                    "<128f", received[0], output + (pe * 8 + row) * 512
                )
            )
    print(
        "PASS 40 cores x 4 PEs, FP32 KV projection [8,5120] x [5120,512], "
        "all partials, inboxes and 4096 outputs match",
        flush=True,
    )


def mla(data, received, result, rotations=6):
    if rotations not in (0, 1, 6):
        raise ValueError("invalid MLA rotation count")
    spill_all = rotations == 6
    # Independent K-panel products in units of 1/64. Each row of the mesh
    # owns one contiguous band of the output, with a half-width final band.
    products, inbox, sums = (offset * TILE for offset in (504, 560, 632))
    output = sums + 8 * 8192
    wrong = 0
    outputs = []
    expected = list(map(bytearray, data))
    bad_transfers = []

    def save(node, offset, values):
        part = fp32(values)
        expected[node][offset : offset + len(part)] = part

    def add(a, b):
        return [x + y for x, y in zip(a, b, strict=True)]

    for row, n in enumerate((128, 128, 128, 128, 64)):
        root = 8 * row
        panels = []
        for p in range(7):
            blocks = []
            for node in range(root, root + 8):
                x = unpack_matrix(data[node], 8 * p, 16 * 128)
                weights = unpack_matrix(data[node], 56 + 64 * p, 128 * n)
                product = multiply(x, weights, k=128, n=n)
                if spill_all:
                    save(node, products + p * 8192, product)
                blocks.append(product)
            panels.append(blocks)

        # The final answer must match a direct sum over all 56 products.
        total = fp32(
            list(map(sum, zip(*(v for panel in panels for v in panel), strict=True)))
        )
        actual = received[root][output : output + len(total)]
        outputs.append(unpack_from(f"<{16 * n}f", actual))
        wrong += sum(
            actual[i : i + 4] != total[i : i + 4] for i in range(0, len(total), 4)
        )

        def transfer(src, dst, slot, partial):
            start = products if slot == 0 else sums + (slot - 1) * 8192
            dest = inbox + slot * 8192
            # A local accumulator reaches SRAM only at publication or at
            # the root. Validate both endpoints and every untouched byte.
            save(root + src, start, partial)
            save(root + dst, dest, partial)
            if (
                received[root + src][start : start + 64 * n]
                != received[root + dst][dest : dest + 64 * n]
            ):
                bad_transfers.append((root + src, root + dst, slot))

        partials = panels[0].copy()
        for slot, panel in enumerate(panels[1:]):
            if slot >= 6 - rotations:
                partials = partials[-1:] + partials[:-1]
                for col, values in enumerate(partials):
                    transfer((col - 1) % 8, col, slot, values)
            for col in range(8):
                partials[col] = add(partials[col], panel[col])
                if spill_all:
                    save(root + col, sums + slot * 8192, partials[col])

        for slot, stride in enumerate((1, 2, 4), 6):
            for col in range(0, 8, 2 * stride):
                transfer(col + stride, col, slot, partials[col + stride])
                partials[col] = add(partials[col], partials[col + stride])
                if spill_all:
                    save(root + col, sums + slot * 8192, partials[col])
        save(root, output, partials[0])
        if fp32(partials[0]) != total:
            raise AssertionError("MLA schedule does not cover K exactly once")

    print(
        f"MLA: {len(bad_transfers)}/{5 * (8 * rotations + 7)} transferred buffers differ from source SRAM, "
        f"{wrong}/9216 FP32 outputs differ from reference",
        flush=True,
    )
    if bad_transfers:
        raise AssertionError(
            f"first mismatched MLA transfer (src, dst, slot): {bad_transfers[0]}"
        )
    for node, image in enumerate(expected):
        compare(node, received[node], image)
    if wrong:
        raise AssertionError("incorrect MLA output")
    with result.open("w", newline="") as out:
        csv = writer(out, lineterminator="\n")
        for r in range(16):
            csv.writerow(
                value
                for band in outputs
                for value in band[r * (len(band) // 16) : (r + 1) * (len(band) // 16)]
            )


def e4m3_units(code):
    """Decode a finite E4M3 byte in units of 1/512, including subnormals."""
    if (code & 0x7F) == 0x7F:
        raise ValueError("NaN in FP8 FFN input")
    exponent, mantissa = divmod(code & 0x7F, 8)
    units = (8 + mantissa) << (exponent - 1) if exponent else mantissa
    return -units if code & 128 else units


def fp8_operands(raw):
    # The fixture uses exact multiples of 1/8, so the projection can use integers.
    decoded = [e4m3_units(v) for v in raw]
    if any(abs(v) > 512 or v % 64 for v in decoded):
        raise ValueError("unexpected FP8 input outside the fixture grid")
    return [v // 64 for v in decoded]


def ffn_fp8(data, received, result):
    from asm import ffn_fp8 as f

    def region(address, panel=0):
        start = address - SRC + panel * f.TILE
        return slice(start, start + f.TILE)

    def weights(image, base, panel):
        start = base - SRC + panel * f.WEIGHT
        return fp8_operands(image[start : start + f.WEIGHT])

    # Check actual transfers independently of arithmetic on the sending core.
    for child in range(1, f.NODES):
        west = child % f.COLS != 0
        parent = child - (1 if west else f.COLS)
        inbox = f.EAST if west else f.SOUTH
        for p in range(f.PANELS):
            if (
                received[child][region(f.TOTAL, p)]
                != received[parent][region(inbox, p)]
            ):
                raise AssertionError(f"FP8 FFN transfer {child} -> {parent}, panel {p}")
    print(f"FP8 FFN: {(f.NODES - 1) * f.PANELS} inboxes match source SRAM", flush=True)

    x = data[0][: f.UP - SRC]
    inputs = [fp8_operands(x[i : i + f.ACT]) for i in range(0, len(x), f.ACT)]
    expected = list(map(bytearray, data))
    # Round ReLU to the nearest nonnegative E4M3 value, ties to even.
    levels = [e4m3_units(v) for v in range(127)]

    def activate(value):
        target = max(0, value) * 8  # 1/64 -> 1/512
        return min(range(127), key=lambda v: (abs(levels[v] - target), v & 1))

    hidden = []
    for node, image in enumerate(data):
        if image[: len(x)] != x:
            raise AssertionError(f"FP8 FFN input differs on core {node}")
        parts = [
            multiply(a, weights(image, f.UP, p), k=f.WIDTH, n=f.WIDTH)
            for p, a in enumerate(inputs)
        ]
        codes = bytes(activate(sum(col)) for col in zip(*parts, strict=True))
        start = f.HIDDEN - SRC
        expected[node][start : start + f.ACT] = codes
        # ReLU inputs are multiples of 1/64. E4M3 rounding preserves this grid.
        hidden.append([levels[v] // 8 for v in codes])

    # Every down-projection term is a multiple of 1/512. Check that even
    # the sum of absolute magnitudes fits in the FP32 significand.
    for row in range(16):
        bound = 8 * sum(sum(h[row * f.WIDTH : (row + 1) * f.WIDTH]) for h in hidden)
        if bound >= 1 << 24:
            raise AssertionError("FP8 fixture exceeds exact FP32 sum bound")

    wrong = 0
    outputs = []
    for p in range(f.PANELS):
        partials = [
            multiply(h, weights(image, f.DOWN, p), k=f.WIDTH, n=f.WIDTH)
            for h, image in zip(hidden, data, strict=True)
        ]
        # Direct sum over all hidden shards, independent of the tree.
        total = fp32(list(map(sum, zip(*partials, strict=True))), 512)
        actual = received[0][region(f.TOTAL, p)]
        wrong += sum(actual[i : i + 4] != total[i : i + 4] for i in range(0, f.TILE, 4))
        outputs.append(actual)
        for node in reversed(range(f.NODES)):
            for inbox in f.children(node):
                child = node + (1 if inbox == f.EAST else f.COLS)
                expected[node][region(inbox, p)] = fp32(partials[child], 512)
                partials[node] = [
                    a + b for a, b in zip(partials[node], partials[child], strict=True)
                ]
            expected[node][region(f.TOTAL, p)] = fp32(partials[node], 512)
        if expected[0][region(f.TOTAL, p)] != total:
            raise AssertionError("FFN reduction tree does not cover all shards")

    print(f"FP8 FFN: {wrong}/{f.ACT * f.PANELS} FP32 outputs differ", flush=True)
    for node, image in enumerate(expected):
        compare(node, received[node], image)
    with result.open("w", newline="") as out:
        csv = writer(out, lineterminator="\n")
        for row in range(16):
            csv.writerow(
                v
                for panel in outputs
                for v in unpack_from(f"<{f.WIDTH}f", panel, row * f.WIDTH * 4)
            )
