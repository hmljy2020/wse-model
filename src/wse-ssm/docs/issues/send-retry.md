# FP8 FFN 在发送队列满时提前结束重试

在包含矩阵乘和发送的程序中，观察到 `WriteNotify` 返回全 1 后，发送核只重试了一次就继续执行。归属待确认。尚未区分访存与计算穿插时的分支行为、外部指令结果写回和汇编编码。

## 复现

在 `src/wse-ssm/` 目录下完成构建后，取 [FP8 FFN](../../scripts/asm/ffn_fp8.py) 的核 7 程序。其余七个核只执行退出，核 6 的 SRAM 继续接收数据。将 NoC 降到 20 MHz，让发送端在首个 ACK 前用满 8 个槽。

```bash
d=build/ffn-pressure
mkdir -p "$d"
PYTHONPATH=scripts python3 - <<'PY'
from pathlib import Path
from asm import ffn_fp8
from asm.blockisa import elf, finish
d = Path("build/ffn-pressure")
(d / "idle.elf").write_bytes(elf(finish(), bytes(1024)))
(d / "core07.elf").write_bytes(ffn_fp8.images()[7])
PY
GFSIM_CORE_PMU_REPORT=0 build/bin/wse-3x3 --nodes 8 --jobs 8 --latency 2 \
  --noc-hz 20000000 --limit 9200 --trace "$d/noc.log" \
  "$d"/idle.elf{,,,,,,} "$d/core07.elf"
grep 'node=7 complete=9' "$d/noc.log"
```

这个短测试有意在网络排空前停止，命令返回非零。判断依据是发送端 PC 和重试记录。程序要提交 10 个 8 KiB 描述符。[发送循环](../../scripts/asm/native.py)应在返回全 1 时继续重试当前块，直到得到有效 TransID。

实测前八次返回 TransID 0 到 7。随后在 tick 13610、13648、14764、14802 收到四次全 1。此后没有新尝试，达到周期上限时核 7 的 PC 已在退出指令 `0x1f1a`，DMA 仍有 8 个槽在用。常规的[九次连续发送测试](../../tests/native_pressure.py)能多次重试并完成第九次发送。

## 影响范围

在 5×8 网格上用 `(node - 1) // 2` 作为父核的实验调度中，核 39 仅提交了 8 个描述符就退出。核 19 等待 10 次到达，无法完成归约。该次运行已停止。README 使用沿行和列相邻节点传送的调度，保留同一套发送重试代码和逐块校验。
