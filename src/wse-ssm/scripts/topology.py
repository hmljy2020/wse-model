"""Mesh wiring and balanced BSP reduction for the two supported shapes."""


def reduce_bsp(terms):
    if len(terms) == 1:
        return terms[0]
    mid = len(terms) // 2
    return f"combine({reduce_bsp(terms[:mid])}, {reduce_bsp(terms[mid:])})"


def connections(rows, cols):
    # Allocate each directed link once. Boundary ports get private idle links.
    for i in range(rows * cols):
        y, x = divmod(i, cols)
        ports = []
        for side, dx, dy in (("n", 0, -1), ("s", 0, 1), ("e", 1, 0), ("w", -1, 0)):
            if 0 <= x + dx < cols and 0 <= y + dy < rows:
                neighbor = i + dy * cols + dx
            else:
                neighbor = f"{side}{i}"
            ports.extend([f"l{neighbor}_{i}", f"l{i}_{neighbor}"])
        yield i, x, y, ports


def topology(rows, cols, bsp):
    nodes = range(rows * cols)
    name = "BspDUT" if bsp else "MeshDUT"
    types = ("BspRequest", "ac.u8") if bsp else ("Port", "Result")
    s = [
        "import pycircuit as ac",
        (
            "from wse.bsp import BspRequest, BspSync, combine"
            if bsp
            else "from wse.router import Link\nfrom wse.network import Port, Result, Endpoint"
        ),
    ]
    s += ["@ac.module", f"def {name}("]
    s.extend(f"    p{i}: {types[0]}," for i in nodes)
    if bsp:
        s += [") -> ac.u8:"]

        tree = reduce_bsp([f"p{i}" for i in nodes])
        s += [f"    return BspSync({tree})"]
    else:
        s += [") -> tuple[" + ", ".join(["Result"] * len(nodes)) + "]:"]
        edges = {}
        calls = []
        for i, x, y, ports in connections(rows, cols):
            edges.update(dict.fromkeys(ports))
            calls.append(f"    r{i} = Endpoint(p{i}, {x}, {y}, {', '.join(ports)})")
        s += [f"    {e} = Link()" for e in edges] + calls
        s += ["    return " + ", ".join(f"r{i}" for i in nodes)]
    return "\n".join(s) + "\n"
