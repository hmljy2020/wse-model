# WSE-SSM 双时钟架构与原生通信

[构建和运行](../README.md) · [回归与性能验证](validation.md) · [已知问题](issues/README.md) · [补丁维护](../patches/ssm/README.md)

## 1. 系统边界

每个节点包含一颗 SSM 和一个 pyCircuit Node。所有节点共用 Core 时钟和相位。每个 Node 通过一对异步 FIFO 连接本地 Router。图中只展开一个节点，接收方向同样适用于其他节点。

```mermaid
flowchart TB
    subgraph core["Core 域 · 1.65 GHz"]
        ssm["SSM · ROB / Commit"] <-->|请求与应答| cu["CU · Command FIFO / SHA / SSA / Wait Table"]
        cu <-->|提交与状态| dma["DMA · SQ / TX / RX"]
        ssm <-->|H/V| hv["本地与远程地址分流"]
        hv <-->|本地| arb["SRAM 仲裁与四路流水线"]
        dma <-->|读源和写目标| arb
        arb <-->|每 Bank 128 B/拍| mem["pyCircuit SRAM · 4 × 25 MiB"]
        arb -->|目标写入提交| cu
        hv <-->|远程| ni["Network Interface"]
        ni <-->|远端访存服务| arb
        dma <--> ni
        cu <--> bsp["BSP 同步树"]
    end
    subgraph cdc["C++ host · 每节点一个 NetworkBridge"]
        tx["TX Async FIFO"]
        rx["RX Async FIFO"]
    end
    subgraph noc["NoC 域 · 2 GHz"]
        router["本地 Router"] <--> links["Link 与相邻 Router"]
    end
    ni --> tx --> router
    router --> rx --> ni
```

- **同域路径**包括指令提交、事件寄存器、订阅与唤醒、H/V 本地请求及应答、DMA 读写 SRAM。BSP 首版沿用独立同步树，按 Core 拍归约和广播。所有本地路径均不收取 CDC 延迟。
- **跨域路径**只传网络包。生产者 Push 经源端 TX 和目标端 RX 各跨域一次。远程 H/V 请求及其应答各走一次这样的路径。禁止跨域组合反馈 `ready` 或直接发送事件脉冲。
- **第一阶段范围**为 Subscribe、Wait、WaitAny、WriteNotify 和 BSP。只做生产者显式 Push。沿用 H/V 的远程读写能力，CU 暂不引入 MCOPY.LD、Pull DMA、完整 GQM 或 MSGB。
- **SSM 边界**为通用外部指令握手、线程 stall 和已有访存接口。通信资源、事件语义、分片和路由仲裁由 pyCircuit 维护。host 负责双时钟推进、异步 FIFO 建模和 SSM 回调适配。沿用 ROB Commit 安全点提交，Dispatch 不接 CU 的 `ready`，核内不增加投机通信队列。

## 2. 模块和构建

| 单时钟顶层 | 5×8 满配实例数 | 状态和实现 |
| --- | ---: | --- |
| [NodeDUT](../model/wse/node.py) | 40 | Core 域。实例化 [CU](../model/wse/cu.py)，连接 H/V、[SRAM 仲裁与阵列](../model/wse/sram.py)、[DMA](../model/wse/dma.py)、[NI](../model/wse/ni.py) 和 BSP 端口 |
| [MeshDUT](../model/wse/network.py) | 1 | NoC 域。实例化 [Router 与 Link](../model/wse/router.py)，封装各节点的注入和弹出端口 |
| [BspDUT](../model/wse/bsp.py) | 1 | Core 域。八个槽按参与掩码归约，寄存后广播释放。当前所有活动节点参加所有槽 |

[拓扑生成器](../scripts/topology.py)产生 Mesh 接线和 BSP 归约树。[CMake](../cmake/CMakeLists.txt)声明各顶层的源文件和依赖，[编译脚本](../scripts/compile.py)分别运行 compile、link 和 emit。输出在 `build/rtl/{node,mesh-*,barrier-*}/` 下的 `gfir/` 和 `cpp/`。两个网格共用同一种 Node。未挂核的 Router 继续转发网络包。

[ELF 和 PV 读写](../model/adapters/pycircuit/node.cpp)绑定到 Node 内同步 Memory 的真实字节。[绑定脚本](../scripts/bindings.py)在构建目录的 C++ bundle 上增加 `pv_row(bank, row)`，按实例名绑定四个 Bank。升级编译器时需要复核绑定。PV 在 Node 求值之外执行，无需额外走时钟。SSM 的 Work/Xfer 先于当拍 Node，PV 先看到此前提交的内容。时序 H/V 和 DMA 经过 SRAM 仲裁。双时钟模式下没有第二份 host SRAM。

## 3. 通用指令握手

SSM 侧的标记识别、发射限制、冲刷、退休握手和结果写回都在[外部指令补丁](../patches/ssm/0001-external-channel.patch)中。补丁定义通用的 `ExternalChannel`，WSE 操作号和寄存器语义由 [CommandChannel](../model/adapters/ssm/channel.hpp) 解释。[隔离构建](../scripts/native_ssm.py)只在本地临时克隆上应用补丁，核对文件清单和修改前后 Git 对象 ID，再生成 `build/ssm-src`。详见[补丁维护说明](../patches/ssm/README.md)。

[实验汇编器](../scripts/asm/native.py)用独立块内四条 `ADDI r1,rs,imm` 承载外部指令，rs 依次取 r2…r5。立即数为 `0x600 | flags | op`，位 8 表示四 PE 协同，位 7 请求应答，位 6 限制后续发射，位 5 要求 release，低四位为操作码。该编码在实验模式中保留，载体仍计入 SSM 退休指令数，r1 为临时寄存器。它尚未采用最终 WSE 机器码。通信不调用 socket 或运行接收轮询循环，退出仍走原有 ACRC。

| op | 模式 | r2、r3、r4、r5 的输入 | 完成条件 |
| --- | --- | --- | --- |
| 6 Subscribe | POST | Counter、累计目标、SPR | 命令入队且资源已预留 |
| 7 Wait | REQ + 发射屏障 | SPR | 消费事件，将 SPR 号写回 r2 |
| 8 WaitAny | REQ + 发射屏障 | 非零 SPR 掩码 | 消费就绪集合中编号最小的一项并返回编号 |
| 9 WriteNotify | REQ + release | 源、目标、节点及 Counter、形状 | 分配后返回 TransID，资源不足返回 64 位全 1 |
| 12 BSP | REQ + 发射屏障 | Slot | 到齐释放，返回 0 |

WriteNotify 的前两个操作数各用低 32 位表示本地字节地址，高 32 位表示相应行步长。r4 的低 8 位为目的节点，位 9…8 为 Counter。r5 的低 32 位为每行字节数，高 32 位为行数减一。总有效载荷为 1 B 至 128 KiB。[SoC 适配器](../model/adapters/ssm/channel.hpp)检查范围并转换成 CU 字段。无效编码、越界、重复占用 SPR 等是模拟器协议错误，尚无架构异常返回。

### 从分配到退休

1. 标量分配阶段按线程和 ROB 块记录标记，保存重命名后的源操作数引用。冲刷撤销标记。Wait、WaitAny 和 BSP 限制同线程年轻块和标量指令发射。WriteNotify 保留年轻访存和依赖 r2 的消费者，允许独立计算。Subscribe 无发射屏障。
2. 最老的不可回滚块在 Work 请求退休。只有到达此处的标记能在 Commit 送出，反压时保持载荷和块位置。release 利用现有 SSM 写缓冲排空和缓存写穿。阻塞期间所有核继续 Work/Xfer。
3. 每核共享一个请求口和一个应答口。请求包含 op、2 位 tid、8 位 tag、是否需应答和四个 64 位操作数。核锁存一次请求，适配器向 Node 保持请求直至接收，下一 Core 沿向核确认。POST 随后可退休。REQ 只提交一次，等待匹配 tid、tag 的 64 位结果。写回使用标记块 r2 对应的物理寄存器，并通过 IEX 的数据转发接口更新已捕获该源的队列项。确认和下一次提交分拍进行。
4. 每线程最多一条已提交未应答的 REQ。线程间轮转选择，允许跨线程乱序完成。显式协同块要求各 PE 到达同一 PC 和模式，由线程 0 提交一次并广播结果。独立指令使用各自的 Tag。Tag 在同线程完成前不会复用。DMA 在途数独立于指令在途数。

## 4. CU、事件和传输

[命令接口](../model/wse/command.py)统一传递操作号、线程、标签和参数。Subscribe 是唯一的 POST。其他操作都经 CU 应答 FIFO 返回结果。应答口和 NI 发送口独立反压。

- 命令 FIFO 和应答 FIFO 各 4 项。Subscribe 在握手时预留 SPR 和正在登记的 Counter，有序出队后写入目标。每核 4 个 SPR 和 4 个 32 位累计 Counter。重复使用 SPR 前必须消费原事件。数据先到时注册直接检查累计值，同拍到达时使用更新后的计数。
- Wait Table 每线程一项。Wait 和 BSP 出队入表后释放命令槽。每个 Core 沿轮查一个线程，命中且应答 FIFO 有空间时，消费一次事件并写入应答，优先于本拍命令出队。应答反压期间保留状态。BSP 使用按槽释放位，同一节点每个槽每轮只提交一次。
- DMA SQ 深度 8。发送侧用 32 位 TransID 的低 3 位索引在途槽，完整编号校验 ACK。下一槽尚忙或 SQ 满时原生 Send 返回全 1，软件只重试这种提交失败，既不分配编号也不发布分片。
- 读源按行和列递增，单个网络 Tile 最多 1024 B。Push 包的 offset 与 enables 的位 8…2 组成分片号，位 0 标记末片，位 1 保留。接收端按源节点和事务槽统计写完的分片。末片给出总数，全部提交后才发一次 Arrival 和一个 kind 5 ACK。允许末片先写完，依赖可靠、无重复传输。发送端收到 ACK 后回收槽位。
- **源区生命周期**　原生返回 TransID 仅代表受理。程序须保留源区到 DMA 读完，当前没有单独的本地完成查询指令。接收端的 Wait 以目标 SRAM 写入为准，不负责使 SSM 已缓存的旧副本失效。

### 沿一条 65 B Push 读代码

运行 `python3 scripts/test.py --roundtrip`，查看 `build/results/latency-2/roundtrip-65/noc.log`。下表取默认频率下第一程的实测 tick。源核为 0，目标核为 1，每个 Core 周期有 40 tick。

| tick | 日志 | 状态由谁推进 |
| ---: | --- | --- |
| 1640 → 1680 | 核 1 `accept=6` → `issue=6` | CU 先预留 SPR，再登记订阅。POST 到此无需应答 |
| 1960 → 2000 | 核 1 `accept=7` → `issue=7` | Wait 进入线程 0 的等待项，命令 FIFO 可以继续出队 |
| 3760 → 3840 | 核 0 `issue=9` → `complete=9 result=0` → `resume=9` | DMA 分配 TransID 0，CU 返回编号，SSM 接收结果 |
| 3960 → 4360 | `tx` → `inject` → `eject` → `rx` | 两端 Bridge 和 Mesh 传输该分片 |
| 4400、4440 → 4520 | 核 1 `write` 4 B、61 B → `arrival=0` | SRAM 跨行写入，RxEngine 确认事务 0 的分片已全部提交，向 CU 送一次通知 |
| 4640 → 4720 | 核 1 `wake` → `complete=7 result=2` → `resume=7` | CU 消费 SPR 2，经应答 FIFO 返回，SSM 接收结果 |
| 4960 | 核 0 `ack=0` | SQ 回收事务 0 的在途槽 |

由此可以分别定位源核取得编号、目标核解除等待、源端回收槽位三个时刻。

## 5. 数据通路与时钟

### 4 Bank SRAM

每个节点的 [SRAM](../model/wse/sram.py) 包含四个独立的 `ac.sync_mem`，每个 Bank 有 204800 行，每行 128 B，合计 100 MiB。按字节地址每 128 B 交织，Bank 编号为 `(addr >> 7) & 3`，行号为 `addr >> 9`，行内偏移为 `addr & 127`。连续四个 Bank 的同一行组成 512 B 条带。PV、H/V、RX 和 DMA 共享这套映射和存储。

每个 Bank 每个 Core 周期可读一行或做一次字节掩码写。四个 Bank 全部读时，单向峰值为 **512 B/拍**，在 1.65 GHz 下为 **844.8 GB/s**。同拍可以在不同 Bank 上读写，写入会占用对应 Bank 的访问机会。H/V 单笔 1 至 256 B，入口预留返回容量。`--latency` 仅设置 H/V 入口延迟。[CoreWrapper 的每拍请求数](issues/corewrapper-bandwidth.md)仍限制单核 TLOAD 吞吐。

[Node](../model/wse/node.py) 为 H、V、网络接收和 DMA 读源各保留一条流水线。仲裁器轮转选出优先请求，再按 H、V、RX、DMA 的顺序接纳与已选 Bank 集合无交集的请求。每个 Bank 可独立选择请求和行号。四个请求各访问一个不同的 Bank 时可同拍获准，发生冲突的请求留在入口。DMA 在获得授权后才推进分片位置。

下表以一次不跨 512 B 条带的本地访问为例。

| Core 沿 | 动作 |
| --- | --- |
| N | 仲裁授权，锁存请求 |
| N+1 | Access 发出同步读或执行字节掩码写，下一笔请求可同时获准 |
| N+2 | Capture 取得同步读结果并对齐，写请求携带完成信息通过 |
| N+3 | Finish 按序交付读数据或写完成。Push 在这里统计已写分片，事务完整才产生 Arrival 和 ACK |
| N+4 | 本地 H/V 应答对 SSM 可见 |

跨条带请求独占连续访问周期，每拍处理当前条带的剩余部分，最后一段访问时可为下一拍重新仲裁。对齐的 1024 B DMA 分片占两拍，非对齐时占三拍。每多一段，完成推迟一拍。读数据按已用字节数拼接并清除请求范围外的内容，写掩码与数据同步移位。NoC 分片大小维持 1024 B 上限，跨条带不会增加包数。排空检查覆盖四条流水线的全部级。`summary.json` 的 `sram_rows` 按实际访问的 128 B Bank 行计数，包括部分读写。

### 网络接口与跨域传输

本地地址和指向本节点的全局地址直接进入 SRAM。远程 H/V 沿用 GlobalBase 和 Window，RREQ、WDAT 和 RDAT、WRSP 都经过 Mesh。[NI](../model/wse/ni.py) 的 TX 队列 4 项，返回队列 8 项，按包轮转。授权时就预留目标队列的容量，发包出队时归还。Push 分片若未触发事务完成，在 Finish 释放预留的 ACK 容量。远程 H/V 请求与 DMA 共用 TX 写口，网络返回与本地 H/V 完成共用应答通路。旁路包单独授权，H/V 本地访问可以同拍返回。冲突时在途请求优先，控制器暂缓补入占用同一输出的新请求，让等待的旁路流量得到服务。RX 与 TX 之间仍共享物理路由资源，尚无独立虚通道或全网无死锁证明。

[NetworkBridge](../model/system/network_bridge.hpp)每节点维护 TX、RX 两个有界 FIFO。默认各 4 项，两级同步。写端握手占槽后，数据从严格晚于写入时刻的第 S 个读域沿起可见。读走后，信用从严格晚于读出时刻的第 S 个写域沿起可复用。Core 1.65 GHz 和 NoC 2 GHz 对应 40 和 33 tick，零相位时 TX 在 tick 0 写入，最早 tick 66 读走，tick 120 归还槽位。每方向 Link 按 64 B/NoC 拍序列化，1 KiB 每跳占 16 拍。Bridge 不重复收取序列化时间。

## 6. Host 调度、排空与调试

[Simulator](../model/system/simulator.cpp)使用[整数时钟](../model/system/clock.hpp)。每个 Core 沿由[线程池](../model/system/scheduler.hpp)先完成所有活动核的 Work，再执行 Xfer。随后[双域驱动](../model/adapters/pycircuit/fabric.cpp)冻结 Bridge 两端沿前状态。只在相应上升沿推进 Node 和 BSP 或 Mesh，最后统一提交读写意图。相同 tick 的数据和信用不能直通。BSP 使用已寄存的到达和释放信号。pyCircuit 由主线程驱动，`--jobs` 控制 SSM 并行度。

[SSM 回调适配器](../model/adapters/ssm/soc_endpoint.hpp)保留每拍 H/V 请求限制、入口延迟、容量和在途事务匹配。[Node 绑定](../model/adapters/pycircuit/node.cpp)在回调与引脚之间转换数据，按 DUT 给出的端口授权和应答推进队列。SRAM 选路、发送完成、DMA ACK、订阅计数和唤醒都由 pyCircuit 决定。`Fabric::observeCore` 和 `observeMesh` 单独记录握手与统计，估算出的链路占用不参与时序控制。

所有核停机后继续运行至 H/V 和应答、CU、DMA、Mesh、FIFO 与在途信用排空。就绪和已预留的 SPR 掩码单列。超时输出 PC、时刻、发送与接收占用、待唤醒线程、DMA 槽和 BSP 等状态。双域宿主支持 `--core-hz`、`--noc-hz`、`--core-phase`、`--noc-phase`、`--bridge-depth`、`--stages`。相位以 tick 计，`--depth` 单独设置 H/V 容量。测试脚本指定 `--check-serial` 时对照运行还会加 `--mesh-first`，交换同沿时两个域的求值次序。

通信日志使用统一 tick。泳道图中的 Wait 从 CU 接受到 wake，Response 从 wake 到 CU 应答，并单独展示 SSM 消费应答的时刻。Mesh 展示注入到弹出的时长，含排队。链路占用在 `summary.json` 汇总。图中的空白区间无法推断核内计算状态。CDC 模型描述离散时钟沿和信用同步，不模拟亚稳态。
