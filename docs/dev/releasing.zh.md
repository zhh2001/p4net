---
description: 确定版本、验证候选代码，构建并检查 wheel 和源码发布包。
---

# 发布流程 { #发版流程 }

在 Linux 检出项目，并安装[开发依赖](contributing.md#development-setup)和[文档依赖](contributing.md#build-the-documentation)。以下命令在仓库根目录的虚拟环境中运行。将 `X.Y.Z` 替换为本次版本号，构建和安装验证使用同一个 shell。

## 选择版本

最终验证前确定发布范围，列出尚未解决的问题，明确哪些问题必须在本次发布前处理。

| 版本 | 适用变更 |
| --- | --- |
| 补丁版 `X.Y.Z` | 保持兼容的缺陷修复。 |
| 次版本 `X.Y.0` | 保持兼容的公开接口新增。 |
| 主版本 `X.0.0` | 按[弃用规则](../api-stability.md#弃用流程)对稳定接口进行不兼容变更。 |

对照上一版本核对名称、签名、文档规定的行为和拓扑快照格式，按各接口的 [API 稳定性约定](../api-stability.md) 判断兼容性。准备 2.0 时，核对[寄存器访问迁移](../api-stability.md#register-migration)及其弃用警告期例外。有调用方式变更时，写明迁移步骤。

## 验证候选版本

使用干净的工作区，记录候选提交。先确认外部工具可用，再检查代码规范、格式、类型、文档和完整运行测试：

```bash
git status --short
git rev-parse HEAD
p4c --version
simple_switch_grpc --version
python -m ruff check .
python -m ruff format --check .
python -m mypy src/p4net tools/benchmark.py
python -m mkdocs build --strict
sudo env "PATH=$PATH" "$(command -v python)" -m pytest \
  --run-integration --run-p4c --run-bmv2
```

三个 pytest 开关在同一次运行中启用。不同 Python 环境串行测试，避免共享的命名空间和接口清理相互影响。记录 Python、p4c、BMv2 版本、测试结果、警告、跳过及未选中的用例，并检查测试命名空间、接口和 BMv2 进程已回收。

[CI 工作流](https://github.com/zhh2001/p4net/blob/main/.github/workflows/ci.yml)在 Ubuntu 22.04 和 24.04 上用 Python 3.10~3.15 运行默认测试集。Ubuntu 24.04 和 Python 3.12 还用于安装包检查和 root 集成测试。P4 工具链任务使用 p4c 和 BMv2，检查两台交换机同时运行时的 CLI 端口识别，并验证两个客户端在没有 CLI 时都能读写 160 位寄存器。它还检查交换机能否拒绝来自原主控和异步备用控制器的越权写入。该任务还检查异步并发示例的连通性和经过两台交换机的双向 TCP 转发。完整工具链测试按上面的命令在 Linux 环境中执行。文档工作流使用 Python 3.10、3.12 严格构建。最终候选提交的两个工作流都应通过。

## 更新版本与变更日志

将 `pyproject.toml` 的 `project.version` 和 `src/p4net/__init__.py` 的 `__version__` 设为同一版本。

检查上一版本以来的提交，补齐 [CHANGELOG.md](../changelog.md)，按新增、变更和修复整理用户可见的内容，并说明兼容性影响。将本次内容放在 `## [X.Y.Z] - YYYY-MM-DD` 下，顶部保留空的 `## [Unreleased]`。日期以本机系统时间为准：

```bash
release_version=X.Y.Z
date +%F
```

提交版本信息后，记录最终提交，再构建交付包。验证后若代码或元数据发生变化，重新运行受影响的检查，并从该提交重新构建。

## 构建 wheel 和源码包

安装构建工具，创建独立的输出目录。`python -m build` 同时生成 wheel 和源码包，[Twine check](https://twine.readthedocs.io/en/stable/#twine-check) 检查包的描述能否在 PyPI 正确渲染。

```bash
set -e
python -m pip install build twine
mkdir -p dist
release_dir="$(mktemp -d "$PWD/dist/p4net-release.XXXXXX")"
python -m build --outdir "$release_dir"
python -m twine check --strict "$release_dir"/*.whl "$release_dir"/*.tar.gz
```

对照 `pyproject.toml` 的 `[project]` 配置，检查 wheel 中的 `*.dist-info/METADATA` 和源码包顶层目录的 `PKG-INFO`。核对包名和版本（`Name`、`Version`）、简介和分类标签（`Summary`、`Classifier`）、Python 版本要求（`Requires-Python`）、许可证（`License-Expression`）及项目链接（`Project-URL`）。检查依赖和可选依赖组（`Requires-Dist`、`Provides-Extra`），留意依赖的版本约束和适用环境。

wheel 应包含库代码，源码包应包含 `pyproject.toml` 选定的源码、文档、示例和测试。CI 的安装包任务会将源码包的文件清单和内容与 Git 已跟踪文件逐一比对。

## 分别验证两种安装方式

将 wheel 和源码包安装到两个全新环境，检查依赖、版本一致性和命令行入口。导入与命令行检查在源码目录之外执行：

```bash
smoke_dir="$(mktemp -d "${TMPDIR:-/tmp}/p4net-install.XXXXXX")"
for kind in wheel sdist; do
  env_path="$smoke_dir/$kind"
  python -m venv "$env_path"
  if [ "$kind" = wheel ]; then
    "$env_path/bin/python" -m pip install "$release_dir"/*.whl
  else
    "$env_path/bin/python" -m pip install "$release_dir"/*.tar.gz
  fi
  "$env_path/bin/python" -m pip check
  (
    cd "$smoke_dir"
    "$env_path/bin/python" -I - "$release_version" <<'PY'
import importlib.metadata
import sys

import p4net

assert importlib.metadata.version("p4net") == p4net.__version__ == sys.argv[1]
print(p4net.__version__, p4net.__file__)
PY
    "$env_path/bin/p4net" --help
  )
done
```

在本次验证矩阵的各 Python 版本中重复安装检查，并通过已安装的包验证本次变更涉及的功能。涉及编译或交换机运行时，要覆盖真实 p4c、BMv2 操作。日志与候选提交、工具版本一同保存。

## 整理本地交付包

将源码提交、变更日志和校验文件保存在发布包目录：

```bash
git rev-parse HEAD > "$release_dir/REVISION"
cp CHANGELOG.md "$release_dir/CHANGELOG.md"
(
  cd "$release_dir"
  sha256sum ./*.whl ./*.tar.gz > SHA256SUMS
  sha256sum --check SHA256SUMS
)
```

交付 wheel、源码包、`SHA256SUMS`、`REVISION`、变更日志和验证摘要，注明测试系统、Python 与工具链版本，以及未执行的检查。性能结果应标明实际测量的提交；需要重新采集时，按[性能指南](../performance.md)准备稳定的测量环境。

## 公开发布

公开发布时，用 `vX.Y.Z` 标签标识已验证的源码提交。根据变更日志撰写 [GitHub 发布说明](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository)，附上已测试的 wheel、源码包和校验文件。

首次通过 GitHub Actions 上传时，在 PyPI 的 `p4net` 项目设置中添加 [Trusted Publisher](https://docs.pypi.org/trusted-publishers/adding-a-publisher/)。所有者填 `zhh2001`，仓库填 `p4net`，工作流文件填 `publish.yml`，环境填 `pypi`。

公开 GitHub Release 后，在 `main` 分支运行 [Publish to PyPI](https://github.com/zhh2001/p4net/actions/workflows/publish.yml)，输入发布标签。工作流依据 `SHA256SUMS` 校验 wheel 和源码包，再上传这两份文件和签名发布证明。如果只上传成功了一份文件，用同一标签重新运行工作流。它会先核对已发布文件的校验和，再上传剩余文件。

在 PyPI 上确认两份文件都显示 Trusted Publishing，并提供来源证明。在干净的环境中安装已发布的版本，验证命令行入口。

发布后记录新增问题，用新版本交付后续修复。完成路线图中的事项时，同步更新路线图。
