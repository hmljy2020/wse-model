"""Build an isolated, patched SSM tree without editing either submodule."""

from pathlib import Path
from shutil import copy2
from subprocess import check_output
from tempfile import TemporaryDirectory
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "external/SuperScalarModel"
PATCH = ROOT / "patches/ssm/0001-external-channel.patch"


def prepare(out):
    if out == SRC or SRC in out.parents or out in SRC.parents:
        raise SystemExit("an isolated build directory is required")
    out.mkdir(exist_ok=True, parents=True)
    # The patch omits private source context. Verify the complete blob IDs
    # before copying any staged files from the disposable local clone.
    with TemporaryDirectory(dir=out.parent) as tmp:

        def git(*args):
            return check_output(["git", "-C", tmp, *args], text=True)

        git("clone", "--quiet", "--shared", "--no-checkout", str(SRC), ".")
        git("read-tree", "HEAD")
        git("apply", "--cached", "--unidiff-zero", str(PATCH))
        diff = git("diff", "--cached", "--full-index", "-U0", "HEAD")

        def blobs(text):
            return [
                s for s in text.splitlines() if s.startswith(("diff --git ", "index "))
            ]

        if blobs(diff) != blobs(PATCH.read_text()):
            raise SystemExit(
                "SSM source or patch changed. Rebase the external channel patch."
            )
        git("checkout-index", "--all")
        # Preserve mtimes on identical inputs for incremental CMake builds.
        for name in git("ls-files", "-z").rstrip("\0").split("\0"):
            src, dst = Path(tmp) / name, out / name
            if not dst.is_file() or src.read_bytes() != dst.read_bytes():
                dst.parent.mkdir(parents=True, exist_ok=True)
                copy2(src, dst)


if __name__ == "__main__":
    prepare(Path(sys.argv[1]).resolve())
