# Experimental external instruction channel

The standalone block marker is four ADDI r1,rs,0x6xx or 0x7xx carriers in the native timing build. Bits 28, 27, 26, 25 are collective, reply, issue fence and
release. Bits 23..20 carry the operation. This ABI uses the renamed r2..r5 sources as
inputs from older blocks and r2 for the result. A marker must be alone in its
block. The assembler reserves these encodings only for native binaries.

Scalar allocation stages the marker. A squashed block withdraws its marker.
The block ROB at the oldest completed non-speculative block proposes retirement
in Work. The instance-owned channel samples the marker operands and presents a
stable tagged request during Commit. Work sees the result on a later edge.
A POST retires after acceptance. Each REQ needs a matching response. An
explicit collective waits for all hardware threads at the same marker PC,
submits once, and fans the result back to participants. Independent operations
use one live request per thread and rotate priority after each acceptance.
No state is shared between SimSys instances.

Fences gate younger scalar and block issue. Release uses the existing SSM
store drain and cache write-through facilities before DMA admission. A release holds younger memory operations and consumers of r2 while independent scalar and compute operations remain eligible. There is no
incoming cache invalidation. Exit remains an ordinary ACRC exit. The host logs
submission, admission, response and stalls, and checks the phase contract and
retirement using PMU counters and independent SRAM comparisons.

## Ownership and build

[0001-external-channel.patch](0001-external-channel.patch) contains the complete
SSM extension, including the declaration of `ExternalChannel`. The patch owns
marker allocation, cancellation, issue gating, retirement, operand collection
and writeback. The [SoC adapter](../../model/adapters/ssm/channel.hpp) interprets
the WSE ABI. The [CU](../../model/wse/cu.py) controls admission, events and
wakeup. Keep native SSM defects in the [issue log](../../docs/issues/README.md).

| Patch location under `TimingSim/` | Responsibility |
| --- | --- |
| `frontend/rob/SPEROB.cpp` | Record the renamed marker operands at allocation |
| `frontend/bctrl/BROB.cpp` | Cancel squashed markers and hold retirement at the head |
| `frontend/bctrl/BIssue.cpp`, `scalar_pe/iex/iex_iq.cpp` | Check younger issue eligibility |
| `infra/SimSys.h`, `infra/SimSys.cpp` | Own per-instance state, release ordering, request selection and result writeback |
| `infra/external_channel.hpp` | Define the generic request and result interface |

After setting up the build environment, run these commands from `src/wse-ssm/`.

```sh
cmake -S . -B build -G Ninja
cmake --build build
```

[The build helper](../../scripts/native_ssm.py) reads the checked-out SSM
commit using a disposable local clone. It stages the patch there with
`git apply --cached --unidiff-zero`. The patch contains additions with zero
context to avoid publishing upstream source lines. Before materializing
`build/ssm-src`, the helper compares the changed paths and full Git blob
IDs on both sides of every changed file against the patch. This detects a
changed base or a misplaced insertion, even if Git accepts the patch.
Unrelated upstream files may advance independently. The extension was tested
with SSM `970edd48e`. Local edits in the upstream working tree are excluded.

## Updating the patch

Review each hook in a disposable checkout of the new SSM revision. Stage the
integration changes including the new header. From that checkout, regenerate
the patch using the absolute path of this project in `WSE_ROOT`.

```sh
git diff --cached --full-index --no-ext-diff -U0 HEAD -- TimingSim \
  | sed -E 's/^(@@ .* @@).*/\1/' > "$WSE_ROOT/patches/ssm/0001-external-channel.patch"
```

Review the diff for upstream context and unrelated changes. Rebuild the
isolated target and run the native protocol, thread and pressure tests before
using the new revision.
