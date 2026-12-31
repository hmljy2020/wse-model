"""C++ emitter adaptations for multiple DUTs and access to the Node's PV rows."""

import re


def insert(path, marker, replacement):
    source = path.read_text()
    if source.count(marker) != 1:
        raise ValueError(
            f"expected a unique pyCircuit binding point {marker!r} in {path}"
        )
    path.write_text(source.replace(marker, replacement))


def expose_sram(cpp):
    # Match the named pyCircuit instances, independent of emitter ordering.
    support = cpp / "pycircuit_support.hpp"
    banks = re.findall(
        r"SyncMemory<gfsim::Bits<1024>, 18, 204800, 1> (\w+);", support.read_text()
    )
    if len(banks) != 4:
        raise ValueError(f"expected four Node SRAM banks, found {banks}")
    cases = []
    for i in range(4):
        suffix = f"memory.bank{i}.ram".encode().hex()
        (bank,) = [name for name in banks if name.endswith(suffix)]
        cases.append(f"case {i}: return pyc_body.{bank}.pv_rows()[row];")
    lookup = " ".join(cases)
    marker = "class SyncMemory {"
    insert(
        support,
        marker,
        marker + "\npublic:\n  auto &pv_rows() { return current_.memory; }\nprivate:",
    )
    marker = "  void Work() override;"
    insert(
        cpp / "sources/wse/node.hpp",
        marker,
        marker
        + f"\n  auto &pv_row(unsigned bank, unsigned row) {{ switch(bank) {{ {lookup} }} __builtin_unreachable(); }}",
    )
    marker = "  void drive("
    insert(
        cpp / "pycircuit_system.hpp",
        marker,
        "  auto &pv_row(unsigned bank, unsigned row) { return root_->pv_row(bank, row); }\n"
        + marker,
    )


def bind(cpp, name):
    # The emitter assumes a single top per executable. Isolate generated
    # symbols in separate translation units, retaining shared packet types.
    source = cpp / f"sources/wse/{name}.cpp"
    parts = sorted(source.parent.glob("*.cpp"))
    if len(parts) > 1:
        source.write_text("\n".join(part.read_text() for part in parts))
    for path in [
        cpp / "pycircuit_support.hpp",
        cpp / "pycircuit_system.hpp",
        source.with_suffix(".hpp"),
        source,
    ]:
        path.write_text(
            re.sub(
                r"\bpyc_(gfir_module_\d+|root|dut|behavior)\b",
                rf"{name}_\1",
                path.read_text(),
            )
        )
    if name == "node":
        expose_sram(cpp)


def ports(out, name, rows, cols):
    ins = ", ".join(f"&v.p{i}" for i in range(rows * cols))
    code = f"""#pragma once
#include "pycircuit_system.hpp"
#include <array>
constexpr unsigned Columns={cols}, Capacity={cols * rows};
static auto pins({name}_dut::Inputs &v) {{ return std::array{{{ins}}}; }}
"""
    if name == "mesh":
        outputs = ", ".join(f"&v.result_{i}" for i in range(rows * cols))
        code += f"static auto pins(const mesh_dut::Outputs &v) {{ return std::array{{{outputs}}}; }}\n"
    (out / "ports.hpp").write_text(code)
