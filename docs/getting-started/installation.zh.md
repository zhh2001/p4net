---
description: 安装 Linux 工具和 p4net 命令行，或在 Python 项目中安装 p4net。
---

# 安装

先安装 Linux 工具。跟随命令行教程时，通过 pipx 全局安装 p4net，即可直接运行 `sudo p4net`。p4net 的 Python 包不包含 P4 编译器和 BMv2。

## 系统要求

- Linux，内核版本不低于 5.4。
- Python 3.10 或更高版本。
- 运行网络需要 root 权限，包括创建网络命名空间、配置链路和启动交换机。定义拓扑和编译 P4 程序可以使用普通账号。

## 安装外部工具 { #required-external-tools }

在 Ubuntu 上，先安装 Python 环境工具和 Linux 网络工具：

```bash
sudo apt update
sudo apt install python3-venv python3-pip iproute2 iputils-ping procps
```

然后按照上游文档安装 P4 编译器和 BMv2。如果使用[外部控制器](../cli.md#使用外部控制器)，且已有编译好的流水线文件，运行 P4Net 的机器可以省略 `p4c`。

- **p4c**：参照[软件包安装说明](https://github.com/p4lang/p4c#installing-packaged-versions-of-p4c)，也可以从源码构建。安装结果需要包含 BMv2 后端，以及 `core.p4` 和 `v1model.p4` 头文件。
- 构建 **BMv2** 时，参照 [`simple_switch_grpc` 构建说明](https://github.com/p4lang/behavioral-model/blob/1.15.9/targets/simple_switch_grpc/README.md#dependencies-and-build-steps)，先构建启用 Protobuf/gRPC 支持的 PI。用 Autotools 构建时，根据 P4Net 版本选择配置参数。

    - **P4Net 2.0**启动时只检查 gRPC 监听端口。只用 P4Runtime 时，使用 `./configure --with-pi --without-thrift`。要通过 [`s1 cli`](../cli.md#switch-cli) 手动查看交换机状态，使用 `./configure --with-pi --with-thrift`，并确保运行实验的 `PATH` 中有 `simple_switch_CLI`。P4Net 会根据 `simple_switch_grpc --help` 自动识别 Thrift 支持，为启用 Thrift 的交换机申请动态端口。
    - **P4Net 1.x** 启动时需要 Thrift，使用 `./configure --with-pi --with-thrift`。第一台交换机的默认 gRPC 端口为 50051，Thrift 端口为 9090。

p4net 使用以下命令：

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

[单交换机 INT 示例](../examples/int.md)和[多跳 INT 示例](../examples/int-multi-hop.md)都用同步客户端设置交换机 ID。运行前请确认所用的 P4Net 版本。

- **P4Net 2.0**的同步和异步客户端都通过 P4Runtime `RegisterEntry` 读写寄存器。请使用 [BMv2 1.15.9](https://github.com/p4lang/behavioral-model/releases/tag/1.15.9) 或更高版本，并搭配 [PI 0.1.7](https://github.com/p4lang/PI/releases/tag/v0.1.7) 或更高版本。从源码构建时，先安装 PI，再重新构建 `simple_switch_grpc`。两个客户端都无需安装 `simple_switch_CLI`。启用 Thrift 时，还可以用 [BMv2 官方 CLI 查看寄存器](../examples/int.md)。
- **P4Net 1.x** 从 1.2.0 起支持寄存器读写，通过 `simple_switch_CLI` 和 Thrift 访问。运行实验时，`PATH` 中需要有这个工具。自行构造 1.x 客户端时需传入 `thrift_address=(host, port)`，`Network` 提供的客户端已配置该地址。

## 通过 pipx 安装 CLI { #install-cli }

Ubuntu 用户可以通过系统软件包安装 pipx。其他发行版请参照 [pipx 安装指南](https://pipx.pypa.io/stable/how-to/install-pipx.html)，并确认可以运行 `sudo pipx --version`。

```bash
sudo apt install pipx
sudo pipx --version
```

pipx 1.6.0 及以上版本可以把 `--global` 放在 `install` 后面。

```bash
sudo pipx install --global p4net
sudo pipx list --global
```

Ubuntu 24.04 默认软件源提供的是 pipx 1.4.3。使用这类较早版本时，可以显式指定相同的[全局安装目录](https://pipx.pypa.io/stable/how-to/configure-paths.html#install-for-all-users)。

```bash
sudo PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin \
  PIPX_MAN_DIR=/usr/local/share/man pipx install p4net
sudo PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin pipx list
```

## 验证安装

在 `pipx list` 的输出中查看 P4Net 版本。如果当前使用 1.x，升级前请先阅读 [2.0 迁移指南](../api-stability.md#register-migration)。再运行帮助命令，确认 `sudo` 能找到并启动 p4net。

```bash
sudo p4net --help
```

pipx 默认将命令入口放在 `/usr/local/bin`，将 p4net 和它的 Python 依赖安装到 `/opt/pipx` 下的独立环境。看到帮助后，继续阅读[快速上手](quickstart.md)。

## 在项目环境中安装 { #project-environments }

如果要在自己的 Python 项目中导入 p4net，或为拓扑脚本使用额外的 Python 依赖，可以将 p4net 安装到项目的虚拟环境中。

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install p4net
python -c "import p4net; print(p4net.__version__)"
```

跟随命令行示例时，先激活该环境，再用它的 p4net 入口启动拓扑。

```bash
sudo "$(command -v p4net)" quickstart.py
```

`command -v` 在 `sudo` 切换用户前找到当前环境中的命令入口。也可以运行 `sudo "$(command -v python)" -m p4net quickstart.py`。

从源码搭建开发环境、运行测试或构建文档，请参阅[贡献指南](../dev/contributing.md#development-setup)。

安装或启动时遇到问题，可查阅[故障排查](../troubleshooting.md)。
