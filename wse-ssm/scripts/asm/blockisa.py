"""Bare-metal BlockISA encodings for the WSE examples, assembled without a toolchain."""

from struct import pack, unpack_from

ENTRY = 0x1000
SRC = 0x20000
SUBSCRIBE, WAIT, WAIT_ANY, SEND, BSP = 6, 7, 8, 9, 12


def addi(rd, rs, imm):
    return (imm << 20) | (rs << 15) | (rd << 7) | 0x15


def slli(rd, rs, imm):
    return (imm << 20) | (rs << 15) | (rd << 7) | 0x7015


def add(rd, lhs, rhs):
    return (rhs << 20) | (lhs << 15) | (rd << 7) | 0x05


def thread_id(rd):
    # C.BSTART.SYS, SSRGET THREAD_ID (0x26), C.BSTOP.
    return pack("<HIH", 0x0840, 0x0260003B | (rd << 7), 0)


def lwi(rd, base, offset=0):
    return ((offset // 4) << 20) | (base << 15) | (rd << 7) | 0x2019


def swi(rs, base, offset=0):
    return ((offset // 4) << 25) | (base << 20) | (rs << 15) | 0x2059


def load_constant(rd, value):
    lui = (value & ~4095) | (rd << 7) | 0x17
    return [lui, addi(rd, rd, value & 4095)]


def block(*words, branch=None):
    # C.BSTART.STD FALL or BSTART.COND with a PC-relative halfword offset.
    if branch is None:
        header = pack("<H", 0x0800)
    else:
        header = pack("<I", ((branch // 2 & 0x1FFFFFF) << 7) | 0x21)
    return header + pack(f"<{len(words) + 1}I", *words, 1)  # BSTOP


def setc_ne(lhs, rhs):
    return (rhs << 20) | (lhs << 15) | 0x1065


def finish():
    # SSM bare-metal exit(0), the only system call in a workload.
    return block(addi(21, 0, 93), addi(2, 0, 0)) + pack(
        "<HIII", 0x0840, 0x0010302B, 1, 0x21
    )


def elf(code, data):
    # ELF64, ET_EXEC, machine 0xe9. RX instructions and RW local SRAM.
    ident = b"\x7fELF\x02\x01\x01"
    header = pack(
        "<16sHHIQQQIHHHHHH", ident, 2, 0xE9, 1, ENTRY, 64, 0, 0, 64, 56, 2, 0, 0, 0
    )
    if ENTRY + len(code) > SRC:
        raise ValueError("code overlaps the SRAM data segment")
    page = 4096
    data_offset = page + (len(code) + page - 1) // page * page
    image = header
    for flags, addr, offset, part in [
        (5, ENTRY, page, code),
        (6, SRC, data_offset, data),
    ]:
        image += pack(
            "<IIQQQQQQ", 1, flags, offset, addr, addr, len(part), len(part), page
        )
    return (image.ljust(page, b"\0") + code).ljust(data_offset, b"\0") + data


def initial_data(image):
    """Extract the initial SRAM data from a generated ELF64 image."""
    (phoff,) = unpack_from("<Q", image, 32)
    stride, count = unpack_from("<HH", image, 54)
    for i in range(count):
        kind, _, offset, addr, _, size = unpack_from("<II4Q", image, phoff + i * stride)
        if kind == 1 and addr == SRC:
            return image[offset : offset + size]
    raise ValueError(f"No data segment at {SRC:#x}")


# B.IOR uses the byte stride in r17. The local FP32 A and result tiles
# occupy one 16-row band even when fewer logical rows are valid.
ND_TO_M16, ND_TO_N8, M16_TO_ND = 22, 23, 25


def dim(index, extent):
    return (extent << 20) | (index << 12) | 0x43


def iot(binding, four_pe, capacity=0):
    # B.IOT PE mode 1 selects PE0 and 7 selects all four threads.
    # SizeCode 0 denotes a source-only operand, 1..10 encode 128 B..64 KiB.
    mode = 7 if four_pe else 1
    size_code = max(1, (capacity - 1).bit_length() - 6) if capacity else 0
    return binding | (mode << 9) | (size_code << 15)


def transfer(op, base, layout, binding, rows, cols):
    return pack(
        "<7I",
        op,
        0x01F01023 | (layout << 7),  # B.DATR
        dim(0, cols),
        dim(1, rows),
        (17 << 20) | (base << 15) | 0x13,  # B.IOR [base, r17]
        binding,
        1,
    )


def tload(base, layout=ND_TO_M16, *, rows=16, cols=16, four_pe=False, fp8=False):
    # A 128-byte cell spans 16 rows (M16) or 8 columns (N8).
    size = 1 if fp8 else 4
    if layout == ND_TO_N8:
        capacity = ((rows * size + 15) // 16) * ((cols + 7) // 8) * 128
    elif layout == ND_TO_M16:
        capacity = ((cols * size + 7) // 8) * 128
    else:
        capacity = rows * cols * size
    binding = iot(0x00086013, four_pe, capacity)  # -> T
    op = 0x38011181 if fp8 else 0x08011181
    return transfer(op, base, layout, binding, rows, cols)


def tstore(base, *, cube=False, rows=16, cols=16, four_pe=False, fp8=False):
    # Read the newest U (matrix) or T (vector) result.
    binding = iot(0x01085013 if cube else 0x00085013, four_pe)
    op = 0x38111181 if fp8 else 0x08111181
    return transfer(op, base, M16_TO_ND, binding, rows, cols)


def tmatmul(m=16, n=16, k=16, *, four_pe=False, fp8=False):
    # BSTART selects A and B.DATR selects B. Both paths accumulate in FP32.
    return pack(
        "<8I",
        0x38031181 if fp8 else 0x08031181,
        0x00701023 if fp8 else 0x00101023,
        0x00002023,  # B.FPATR no conversion
        dim(0, m),
        dim(1, n),
        dim(2, k),
        iot(0x00184093, four_pe, 16 * n * 4),  # T#1, T#0 -> U
        1,
    )


# B.IOT names relative sources in the T and U hands. Index 0 is newest.
T0, T1, U0, U1 = 0, 1, 16, 17


def tadd(cols=16, *, rows=16, four_pe=False, sources=(T1, T0), to_u=False):
    # LB2 describes the physical pitch implied by SizeCode. M16 has at
    # least two FP32 columns per 128-byte cell, even for one valid column.
    physical_cols = 1 << max(1, (cols - 1).bit_length())
    lhs, rhs = sources
    binding = 0x00084013 | (lhs << 20) | (rhs << 26) | (int(to_u) << 7)
    return pack(
        "<6I",
        0x08019181,  # TADD.F32
        dim(0, cols),
        dim(1, rows),
        dim(2, physical_cols),
        iot(binding, four_pe, 16 * physical_cols * 4),
        1,
    )


def trelu(cols=16):
    # TRELU.F32 on the latest cube output, U#0 -> T.
    binding = iot(0x01085013, False, 16 * cols * 4)
    return pack("<6I", 0x09719181, dim(0, cols), dim(1, 16), dim(2, cols), binding, 1)


def tcvt_e4m3(cols):
    # TCVT.F32 -> E4M3, saturating. M16 inherits its pitch from the source.
    binding = iot(0x00085013, False, 16 * cols)
    return pack("<6I", 0x09B19181, 0x1C701023, dim(0, cols), dim(1, 16), binding, 1)


def per_pe(rd, base, shift):
    # r14 is THREAD_ID. A PE owns 64 KiB of weights and 4 KiB of output.
    return [*load_constant(rd, base), slli(15, 14, shift), add(rd, rd, 15)]


def wait_word(offset, value):
    return block(lwi(5, 7, offset), addi(4, 0, value), setc_ne(5, 4), branch=0)


def rendezvous(offset):
    # r16 = SRC + 4 * THREAD_ID. Each PE publishes to a distinct word.
    code = block(addi(5, 14, 1), swi(5, 16, offset))
    for pe in range(4):
        code += wait_word(offset + 4 * pe, pe + 1)
    return code
