# CoreWrapper 持续访存带宽

5×8 DeepSeek-V3 MLA 投影的 X/W 读取每笔 128 B，因此**每核持续读取上限为 128 B/Core 周期**，H/V 合计。这个上限取决于请求大小。[请求结构](../../external/SuperScalarModel/TimingSim/common/include/GFUSim.h#L44)能容纳 256 B，不能据此推断 TLOAD 会发出 256 B 请求。CU 的 DMA 直接参与 SRAM 仲裁，不经过 CoreWrapper。仅增加 SRAM Bank 数无法突破这条 TLOAD 路径的上限。

## 原生模型的请求与返回路径

SSM `970edd48e`，本项目启用 [`core.soc_enable=true`](../../model/adapters/ssm/core.cpp#L44)。每个 Core 周期，[CoreWrapper](../../external/SuperScalarModel/common_inc/wrapper/core_wrapper.cpp#L169) 的 `Work()` 调用一次 [`AcceptCoreReq()`](../../external/SuperScalarModel/common_inc/wrapper/core_wrapper.cpp#L47)，从所有核内队列合计最多接收一笔请求。`Xfer()` 调用一次 [`MuxToCore()`](../../external/SuperScalarModel/common_inc/wrapper/core_wrapper.cpp#L143)，最多向核内返回一笔结果。H/V 各自可以发送已排队的请求，但不能提高长期吞吐。

## 复现与实测

运行 `python3 scripts/test.py --mla -j20`，查看 `build/results/latency-2/mla-tree/core_0_pmu.log`。本次 `wrapper_core_full`、`wrapper_core_rsp_full`、`wrapper_tx_not_ready` 均为 0。

另在启用 SSM 核内轨迹的运行中，按地址 `[0x20000, 0x9e000)` 筛选核 0 的 X/W 访问。`rd_req` 和 `rd_resp` 各有 4032 笔，每笔 128 B，各自分布在 4032 个不同的周期。首末请求之间含首尾共 4132 拍，平均 124.90 B/拍，达到该请求粒度下持续读取上限的 97.6%。本次运行另有[矩阵乘数值偏差](matmul.md)，带宽统计仅用于时序分析。
