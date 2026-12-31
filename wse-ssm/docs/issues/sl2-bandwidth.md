# 核内带宽配置未同步到 SL2

SSM `970edd48e`。单独修改 `core.sharetreg_bandwidth_bytes` 可以改变 ShareTReg 读侧的带宽预算，但实际 SL2 实例的下行请求预算和共享寄存器写回带宽保持原值。

## 单核复现

使用 [LoopbackSoc 单核程序](../../tests/native_matmul.cpp)和 [FFN 首个乘积](../../tests/matmul.py)的输入。保留 `core.soc_enable=true`，分别传入下表中的核心带宽值，不传 `sl2.*` 覆盖项。用只读观测记录 [GroupLayer 构造参数](../../external/SuperScalarModel/TimingSim/group/group_layer.cpp#L44)中的 `sharetregReadBandwidthBytes` 和 [L2::Build](../../external/SuperScalarModel/TimingSim/group/tlsu/L2/l2_top.cpp#L240) 返回时的 `m_config`。

| 核心配置 B/拍 | ShareTReg 读 B/拍 | SL2 下行请求数/拍 | SL2 共享写 B/拍 | Tag 请求数/拍 | RWDB 发送数/拍 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 128 | 128 | 2 | 128 | 2 | 2 |
| 256 | 256 | 2 | 128 | 2 | 2 |
| 512 | 512 | 2 | 128 | 2 | 2 |

三次均在 178 拍正常退出，收到 31 个应答。表中是配置预算，未测得 512 B/拍的持续吞吐。原有[数值偏差](matmul.md)仍保留。

## 原因与影响

[`Core::BuildL2()`](../../external/SuperScalarModel/TimingSim/core/Core.cpp#L970) 将派生值写入局部变量 `sl2Config`。[创建实际 L2 时](../../external/SuperScalarModel/TimingSim/core/Core.cpp#L1060)只传入模拟器和实例编号。[L2 构造函数](../../external/SuperScalarModel/TimingSim/group/tlsu/L2/l2_top.cpp#L66)重新读取自己的 `m_config`，并用它初始化 BHU 和 RWDB。局部变量中的派生值未传入这两个模块。

按 128 B 一笔计算，本次 Tag 和 RWDB 总发送预算各为 256 B/拍，[共享写回](../../external/SuperScalarModel/TimingSim/group/tlsu/L2/l2_rwdb.cpp#L646)还受 128 B/拍的单独限制。外部访问另受 [CoreWrapper](corewrapper-bandwidth.md) 限制。以上结论仅适用于本次配置和路径。
