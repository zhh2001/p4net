---
description: 搭建 p4net 开发环境、运行检查、构建文档及提交变更。
---

# 贡献指南

## 讨论改动

涉及设计或范围较大的改动，先在 [GitHub Issues](https://github.com/zhh2001/p4net/issues) 讨论方案，再提交 Pull Request。小修复和范围明确的改进可以直接提交。

## 开发环境 { #development-setup }

克隆仓库，创建虚拟环境，再以可编辑模式安装 p4net 和开发工具。如果 Ubuntu 上还没有 Git，可以用 `sudo apt install git` 安装。

```sh
git clone https://github.com/zhh2001/p4net.git
cd p4net
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
pre-commit install
```

从这个环境启动拓扑时，请使用[当前虚拟环境中的 p4net 命令](../getting-started/installation.md#project-environments)。

## 提交前检查 { #before-submitting }

激活虚拟环境后，在仓库根目录运行以下检查。

```sh
python -m ruff check .
python -m ruff format --check .
python -m mypy src/p4net
python -m pytest
```

### 集成测试 { #integration-tests }

默认测试集会排除需要 root 权限、p4c 或 BMv2 的测试。请先[安装外部工具](../getting-started/installation.md#required-external-tools)，确认工具链支持[通过 P4Runtime 访问寄存器](../getting-started/installation.md#register-access)。用以下命令启用全部测试。要覆盖所有用例，请使用启用 Thrift 的 BMv2，并确保 `PATH` 中有 `simple_switch_CLI`。三项单跳和多跳 INT 队列深度测试通过该工具设置队列速率，缺少任一条件时会跳过。禁用 Thrift 时，CLI 测试会验证命令不可用的提示。已启用 Thrift 但缺少工具时，会跳过官方 CLI 查表测试。

```sh
sudo env "PATH=$PATH" "$(command -v python)" -m pytest \
  --run-integration --run-p4c --run-bmv2
```

### CI 测试矩阵 { #ci-matrix }

[CI 工作流](https://github.com/zhh2001/p4net/blob/main/.github/workflows/ci.yml)在 Ubuntu 22.04 和 24.04 上用 Python 3.10~3.15 运行默认测试集。另有一个任务以 root 权限运行网络命名空间集成测试。

## 构建文档 { #build-the-documentation }

文档站使用 Cairo 和 Pango 生成分享图片。在 Ubuntu 上先安装系统库，再在已激活的虚拟环境中安装文档依赖，并从仓库根目录构建。

```sh
sudo apt install libcairo2 libpango-1.0-0 libpangoft2-1.0-0
python -m pip install -e '.[docs]'
python -m mkdocs build --strict
```

## 提交信息

提交信息建议用 `type: subject` 的格式，例如 `docs: clarify installation steps`。可用类型为 `feat`、`fix`、`chore`、`docs`、`test`、`refactor`、`ci` 和 `build`。

英文原文见仓库中的 [CONTRIBUTING.md](https://github.com/zhh2001/p4net/blob/main/CONTRIBUTING.md)。
