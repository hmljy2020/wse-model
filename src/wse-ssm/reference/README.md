# PTO ISA 参考版本

`pto-spec` 是可选的参考子模块。它固定在 PTO ISA 0.61.0 草案的提交 `a55795eba965833de79942d9b86faa4d27e3b075`。仿真器的构建和测试不依赖这份规范。

有上游仓库读取权限时，在 `src/wse-ssm/` 目录下显式检出。

```bash
git submodule update --init --checkout -- reference/pto-spec
```

也可以使用原始归档 `pto-spec-1229.zip`。先用 `sha256sum` 核对归档，再解压到本地空目录。该归档包含独立的 Git 仓库，保留在本地。

```text
93c1804b1409961a6a95e64ae48987129abfa242194df0600be84fcc9e68fdea  pto-spec-1229.zip
```

通信接口见规范中的 `asl/arch/programming-model/wse-event-profile.asl` 和 `asl/arch/programming-model/sync-agent.asl`。当前模拟器使用的实验指令接口见[架构说明](../docs/architecture.md)。
