---
description: 升级到 P4Net 2.0，调整交换机与控制器参数，验证 P4Runtime 寄存器读写和可选的 BMv2 CLI。
---

# 升级到 P4Net 2.0

已有的 `read_register()` 和 `write_register()` 调用可以继续使用。2.0 的同步和异步客户端都通过 P4Runtime 访问寄存器，不再调用 `simple_switch_CLI`，请求失败也不会回退到 Thrift。

## 1. 检查实验需要的工具

- 读写寄存器需要 BMv2 1.15.9 或更高版本，搭配 PI 0.1.7 或更高版本。仅升级 Python 包无法给交换机增加支持。参见[工具链安装说明](getting-started/installation.md#register-access)。
- 如果还需要用 `simple_switch_CLI` 手动查看交换机状态，请保留启用 Thrift 的 BMv2，并将该命令加入实验进程的 `PATH`。只使用 P4Runtime 时可以禁用 Thrift。

## 2. 升级原有安装

按原来的安装方式选择一组命令。新建环境请直接阅读[安装指南](getting-started/installation.md)。

**pipx 全局安装**（pipx 1.6.0 及以上）

```bash
sudo pipx upgrade --global p4net
sudo pipx list --global
```

**旧版 pipx**（原先安装在 `/opt/pipx`）

```bash
sudo PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin \
  PIPX_MAN_DIR=/usr/local/share/man pipx upgrade p4net
sudo PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin pipx list
```

**项目虚拟环境**（在项目根目录执行）

```bash
.venv/bin/python -m pip install --upgrade p4net
.venv/bin/python -c "import p4net; print(p4net.__version__)"
```

## 3. 调整拓扑和控制器代码 { #arguments }

从 1.x 升级时，检查下表中的调用。2.0 直接移除了旧参数，并调整了部分参数的传入方式，未经过通常的两个次版本弃用警告期。

| 使用的接口 | 需要调整的代码 |
| --- | --- |
| `Topology.add_switch()`、`P4Switch`、`BMv2Switch` | 删除 `thrift_port`。需要固定 P4Runtime 端口时保留 `grpc_port`。 |
| 直接构造 `P4Switch` | 用关键字传入 `cpu_port`、`log_level` 和 `pcap_enabled`。 |
| `P4RuntimeClient`、`AsyncP4RuntimeClient` | 删除 `thrift_address`。 |
| 直接构造 `AsyncP4RuntimeClient` | 如需指定选举 ID，用 `election_id=(high, low)` 传入。 |

旧拓扑快照可直接交给 `Topology.from_dict()`。导入时会忽略 `thrift_port`，再次调用 `to_dict()` 时不会导出这个字段。

`Network` 自动为启用 Thrift 的交换机分配 CLI 端口，避开所有计划使用的 gRPC 端口。如果直接启动多台 `BMv2Switch`，先把所有 gRPC 端口放入集合 `ports`，再为每台交换机调用 `start(reserved_ports=ports)`。每次启动都使用同一个集合，分配到的 CLI 端口也会加入其中。

## 4. 验证寄存器和 CLI { #register-migration }

运行[单交换机 INT 示例](examples/int.md)，确认监听器输出 `switch=1`。要在 Python 中核对写入值，可使用[同步读写示例](examples/int.md#register-check)或[异步示例](async-client.md#async-registers)。备用控制器可以读取寄存器，写入需要主控权。

如果脚本使用固定的 Thrift 端口，改为读取 `net.switch("s1").bmv2.thrift_port`。该只读属性返回当前 CLI 端口，端口不可用时返回 `None`。重启后请重新读取。交互操作时可直接输入 [`s1 cli`](cli.md#switch-cli)。

出现 `UNIMPLEMENTED` 或 `NotPrimaryError` 时，按[寄存器故障排查](troubleshooting.md#register-errors)检查交换机和控制器。
