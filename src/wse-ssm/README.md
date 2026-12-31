# WSE-SSM

WSE-SSM 是一个多核时序模拟器。它把 SuperScalarModel（SSM）的 gfsim 时序核接入 pyCircuit 实现的二维 Mesh，支持 3×3 和 5×8 两种拓扑。每个核执行独立的 ELF，可以从指令提交一路跟踪到远端 SRAM 写入、事件唤醒和后续计算。

[架构与协议](docs/architecture.md) · [回归与性能验证](docs/validation.md) · [已知问题](docs/issues/README.md) · [SSM 补丁](patches/ssm/README.md) · [NoC 带宽分析](docs/reports/deepseek-noc-roofline.md) · [PTO 参考版本](reference/README.md)

## 一次跨核传输如何完成

1. 接收核用 `Subscribe` 订阅到达计数。发送核执行 `WriteNotify`，在 ROB 退休点向通信单元（CU）提交命令。遇到反压时，核保留请求直到 CU 接收。
2. 发送端 DMA 从本地 SRAM 读取数据，经 Mesh 推送到目标节点。目标端完成 SRAM 写入后更新到达计数。
3. 计数达到订阅目标时，CU 置位事件。接收核执行 `Wait` 消费事件，若事件尚未就绪，发起等待的线程停顿。其他线程和网络仍可前进。

| 实现 | 职责 |
| --- | --- |
| [SSM 时序核与适配器](model/adapters/ssm/) | 执行指令、处理退休握手和线程停顿，通过 H/V 端口访存 |
| [pyCircuit 节点](model/wse/node.py) · Core 域，默认 1.65 GHz | [CU](model/wse/cu.py) 管理订阅和事件，[DMA](model/wse/dma.py) 搬运数据，[SRAM](model/wse/sram.py) 按 4 个 Bank 仲裁，每个 Bank 每拍 128 B |
| [pyCircuit 网络](model/wse/network.py) · NoC 域，默认 2 GHz | [Router 和 Link](model/wse/router.py) 负责包转发 |
| [C++ 仿真主循环](model/system/simulator.cpp) | 推进两个时钟域，通过每个节点的[异步 FIFO](model/system/network_bridge.hpp) 交换网络包 |

## 构建与测试

需要小端 Linux、Git、CMake 3.25+、Ninja、Python 3.11+、C++20 工具链，以及版本匹配的 LLVM 和 MLIR 22.1.8。构建需要 pyCircuit 和 SuperScalarModel 两个子模块的读取权限。以下命令从 wse-model 仓库根目录开始，进入 `src/wse-ssm/` 后，后续命令均在该目录下执行。

```bash
git submodule update --init --recursive -- external/pyCircuit src/wse-ssm/external/SuperScalarModel
cd src/wse-ssm
cmake -S . -B build -G Ninja -DWSE_JOBS=8
cmake --build build
ctest --test-dir build --output-on-failure
```

构建脚本在隔离副本中应用[通用外部指令补丁](patches/ssm/0001-external-channel.patch)，保留上游工作树。若依赖未被自动发现，可在配置时指定 `-DLLVM_DIR=...`、`-DMLIR_DIR=...` 和 `-Dzstd_LIBRARY=...`。使用其他构建目录时，将 `WSE_BUILD` 设为其绝对路径。

## 运行模拟

```bash
python3 scripts/test.py --roundtrip --check-serial
python3 scripts/test.py --exchange 40 -j20 --check-serial
python3 scripts/test.py --help
```

[运行脚本](scripts/test.py)自动生成逐核 ELF，支持往返、四 PE 交换、FFN、Ring、KV 和 MLA。用 `-j` 设置宿主线程数，`--check-serial` 会额外以单线程反转同沿时钟的求值次序，比较逐核 SRAM、统计和 NoC 日志。

## 最新结果 · 5×8 Mesh 上的大型 FP8 FFN

```bash
python3 scripts/test.py --ffn-fp8 -j20
```

[这个两层 ReLU FFN](scripts/asm/ffn_fp8.py)处理 16 个 token，维度为 **1280 → 5120 → 1280**。两层共有 13,107,200 个权重，矩阵乘共执行 209,715,200 次乘加。输入和权重由固定种子生成，使用单位缩放的 FP8 E4M3。

- 上投影时，每核持有相同的 `X[16,1280]` 和独立的 128 个隐藏通道。沿 K 维分 10 块做 FP8 矩阵乘，在核内用 FP32 累加，然后执行 ReLU 和 TCVT，将激活转回 E4M3。
- 下投影时，每核用 FP8 激活和权重计算 10 个 `[16,128]` 输出分块。各核合并收到的部分和，非根核用 `WriteNotify` 推送一个 8 KiB 的 FP32 分块，同时可加载下一块。
- 归约沿相邻节点进行。各行向西逐跳累加，第 0 列向北累加。核 0 保存完整的 `[16,1280]` FP32 输出。

**通信校验通过，数值校验失败。** 每核启用 1 个 PE，Core 为 1.65 GHz，NoC 为 2 GHz，H/V 入口延迟为 2 个 Core 周期。

| 指标 | 实测结果 |
| --- | --- |
| 全网仿真时间 | 15,772 个 Core 周期，19,117 个 NoC 周期，约 9.558 µs |
| 全网 Tile 操作 | Cube 800 次，Vector 830 次，TLSU 2430 次 |
| 跨核传输 | 390 个描述符，3120 个 1 KiB 分片，390 次 Arrival |
| 收件区逐字节比对 | 390 / 390 均与对应发送端的 SRAM 数据一致 |
| 核 0 最终输出 | 20,480 / 20,480 个 FP32 元素与独立参考不符 |

![FP8 FFN 泳道图，核 38 的计算与通信，以及核 39 至核 0 归约路径上各跳的传输窗口](docs/ffn-40.svg)

核 38 的前 9 次发送都与下一块的 TLOAD 重叠，浅绿色标出了这些区间。发送与 Cube 执行没有重叠，10 次接收中有 4 次与 Cube 执行重叠。图中每个收发窗口从首个分片注入 Mesh 计到最后一个分片离开 Mesh。下半部分沿核 39 到核 0 的路径展示 10 个分块如何逐跳传递。

[独立参考](scripts/reference.py)按 E4M3 舍入规则计算激活，再核对输出和逐核 SRAM。上投影首个分块的矩阵乘偏差可在[独立 SSM 时序核](docs/issues/matmul.md#单核-fp8-ffn-复现)上复现。数值校验失败时，脚本返回非零退出码，并保留轨迹，不生成 `output.csv`。

### 查看运行轨迹

默认结果目录为 `build/results/latency-2/ffn-fp8-40/`。直接打开 `swimlanes.html` 查看通信泳道，或将 `swimlanes.json` 导入 Perfetto。`summary.json` 保存仿真统计，`core_*_pmu.log`、`noc.log` 和 `ram*.bin` 分别保存核计数器、通信事件和逐核 SRAM 数据段。

上图额外采集了 gfsim 核内轨迹。采集前后，仿真统计、NoC 日志和 40 份 SRAM 数据逐字节一致。如果已有配套的 `core0.json` 至 `core39.json`，可重新生成包含核内执行单元的泳道图。

```bash
python3 scripts/swimlanes.py build/results/latency-2/ffn-fp8-40 --core-traces /path/to/core-traces
```
