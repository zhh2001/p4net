---
description: 安装 Linux 工具和 p4net 命令行，或在 Python 项目中安装 p4net。
---

# 安装

先安装 Linux 网络工具、p4c 和 BMv2，再按使用方式选择一种安装方法。Python 包不包含 P4 编译器和交换机。

- 要运行示例和交互命令，建议[用 pipx 全局安装 CLI](#install-cli)，之后可以直接执行 `sudo p4net`。
- 要在 Python 脚本中导入 `p4net`，请安装到[项目虚拟环境](#project-environments)。该环境也提供 CLI。

如果已经安装过 P4Net，请参阅[升级指南](../migration.md)。

## 系统要求

- Linux，内核版本不低于 5.4。
- Python 3.10 或更高版本。
- 运行网络需要 root 权限，包括创建网络命名空间、配置链路和启动交换机。定义拓扑和编译 P4 程序可以使用普通账号。

## 安装外部工具 { #required-external-tools }

在 Ubuntu 上，先安装以下软件包。

```bash
sudo apt update
sudo apt install python3-venv python3-pip iproute2 iputils-ping procps git
```

Git 用于下载示例。接下来依次安装以下工具。

1. 按 [p4c 安装说明](https://github.com/p4lang/p4c#installing-packaged-versions-of-p4c)安装编译器，确保包含 BMv2 后端及 `core.p4` 和 `v1model.p4` 头文件。已有编译产物并由[外部控制器](../cli.md#使用外部控制器)下发流水线时，本机可以省略 p4c。
2. 安装支持 Protobuf 和 gRPC 的 PI。若要运行全部示例，包括 INT，请先核对[寄存器所需的版本](#register-access)。
3. 按 [BMv2 构建说明](https://github.com/p4lang/behavioral-model/blob/1.15.9/targets/simple_switch_grpc/README.md#dependencies-and-build-steps)构建 `simple_switch_grpc`。使用 Autotools 时，按实验需要选择一行配置。

| 实验需要 | BMv2 配置命令 |
| --- | --- |
| 通过 P4Runtime 管理交换机，包括读写寄存器 | `./configure --with-pi --without-thrift` |
| 还要用 [`s1 cli`](../cli.md#switch-cli) 打开 BMv2 官方 CLI | `./configure --with-pi --with-thrift` |

两种构建都能运行 P4Net。使用官方 CLI 时，实验进程还需能从 `PATH` 找到 `simple_switch_CLI`。

下表列出运行示例所用的命令。

| 命令 | 用途 | 所属软件包或组件 |
| --- | --- | --- |
| `p4c` | 编译 P4_16 v1model 程序 | 含 BMv2 后端的 p4c |
| `simple_switch_grpc` | 运行交换机并提供 P4Runtime 服务 | BMv2 |
| `ip`、`tc` | 管理命名空间、链路、地址和流量控制 | `iproute2` |
| `ping` | 在主机中检查连通性 | `iputils-ping` |
| `sysctl` | 配置命名空间中的网络参数 | `procps` |

确认这些命令均可通过 `PATH` 找到：

```bash
p4c --version
simple_switch_grpc --version
ip -V
tc -V
ping -V
sysctl --version
```

将拓扑渲染为 SVG、PNG 或 PDF 需要 Graphviz，可通过 `sudo apt install graphviz` 安装。仅导出 DOT 文件不需要 Graphviz。

## 寄存器访问 { #register-access }

[单交换机 INT](../examples/int.md) 和[多跳 INT](../examples/int-multi-hop.md) 都要把交换机 ID 写入寄存器。请使用 [BMv2 1.15.9](https://github.com/p4lang/behavioral-model/releases/tag/1.15.9) 或更高版本，搭配 [PI 0.1.7](https://github.com/p4lang/PI/releases/tag/v0.1.7) 或更高版本。若从源码升级 PI，安装后需重新构建 `simple_switch_grpc`。

同步和异步客户端都通过 P4Runtime `RegisterEntry` 读写寄存器，无需安装 `simple_switch_CLI`。

## 通过 pipx 安装 CLI { #install-cli }

Ubuntu 用户可以通过系统软件包安装 pipx。其他发行版请参照 [pipx 安装指南](https://pipx.pypa.io/stable/how-to/install-pipx.html)，并确认可以运行 `sudo pipx --version`。

```bash
sudo apt install pipx
sudo pipx --version
```

根据版本选择下面一组命令。

**pipx 1.6.0 及以上版本**

```bash
sudo pipx install --global p4net
sudo pipx list --global
```

**旧版 pipx（包括 Ubuntu 24.04 默认提供的 1.4.3）**

显式指定[全局安装目录](https://pipx.pypa.io/stable/how-to/configure-paths.html#install-for-all-users)。

```bash
sudo PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin \
  PIPX_MAN_DIR=/usr/local/share/man pipx install p4net
sudo PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin pipx list
```

### 验证安装

在 `pipx list` 的输出中确认 P4Net 版本，再检查 `sudo` 能否启动 CLI。

```bash
sudo p4net --help
```

上述全局安装将命令入口放在 `/usr/local/bin`，将 p4net 和它的 Python 依赖安装到 `/opt/pipx` 下的独立环境。看到帮助信息后，继续阅读[快速上手](quickstart.md)。

## 在项目环境中安装 { #project-environments }

如果要在自己的 Python 项目中导入 p4net，或为拓扑脚本使用额外的 Python 依赖，可以将 p4net 安装到项目的虚拟环境中。

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install p4net
python -c "import p4net; print(p4net.__version__)"
```

先验证当前环境的 CLI 能否运行。

```bash
sudo .venv/bin/p4net --help
```

按[快速上手](quickstart.md)创建 `quickstart.py` 和 `port_swap.p4` 后，在两个文件所在的目录运行 `sudo "$(command -v p4net)" quickstart.py`。保持虚拟环境处于激活状态，`command -v` 就能在 `sudo` 切换用户前找到正确的入口。

从源码搭建开发环境、运行测试或构建文档，请参阅[贡献指南](../dev/contributing.md#development-setup)。

安装或启动时遇到问题，可查阅[故障排查](../troubleshooting.md)。
