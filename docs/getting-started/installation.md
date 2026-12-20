---
description: Set up the Linux tools and install P4Net for CLI experiments or Python projects.
---

# Installation

Install the Linux networking tools, p4c and BMv2 first. The Python package does not include the compiler or switch. Then choose one installation method.

- **For examples and interactive commands**, [install the CLI globally with pipx](#install-cli) to run `sudo p4net`.
- **For Python scripts**, [install P4Net in a project virtual environment](#project-environments). It includes its own CLI.

For an existing installation, see [Upgrade to P4Net 2.0](../migration.md).

## System requirements

- Linux with kernel 5.4 or newer.
- Python 3.10 or newer.
- Root privileges to run a network, including creating network namespaces, configuring links and starting switches. Defining a topology and compiling P4 programs can use your regular account.

## Install the external tools { #required-external-tools }

On Ubuntu, start with these packages.

```bash
sudo apt update
sudo apt install python3-venv python3-pip iproute2 iputils-ping procps git
```

Use Git to download the examples. Install the P4 tools in this order.

1. Follow the [p4c installation instructions](https://github.com/p4lang/p4c#installing-packaged-versions-of-p4c). Include the BMv2 backend and the `core.p4` and `v1model.p4` headers. You can omit p4c on this machine if an [external controller](../cli.md#using-an-external-controller) loads precompiled pipelines.
2. Install PI with Protobuf and gRPC support. To run all examples, including INT, check the [register requirements](#register-access) before building.
3. Build `simple_switch_grpc` using the [BMv2 instructions](https://github.com/p4lang/behavioral-model/blob/1.15.9/targets/simple_switch_grpc/README.md#dependencies-and-build-steps). With Autotools, choose one configuration below.

| What you need | BMv2 configuration |
| --- | --- |
| P4Runtime control, including register access | `./configure --with-pi --without-thrift` |
| P4Runtime plus the official BMv2 CLI via [`s1 cli`](../cli.md#switch-cli) | `./configure --with-pi --with-thrift` |

P4Net runs with either build. For the official CLI, also put `simple_switch_CLI` on the experiment's `PATH`.

The examples use the following commands.

| Command | Purpose | Provided by |
| --- | --- | --- |
| `p4c` | Compile P4_16 v1model programs | p4c with the BMv2 backend |
| `simple_switch_grpc` | Run switches and serve P4Runtime | BMv2 |
| `ip`, `tc` | Manage namespaces, links, addresses and traffic control | `iproute2` |
| `ping` | Check connectivity from hosts | `iputils-ping` |
| `sysctl` | Configure network settings in namespaces | `procps` |

Check that the commands are on `PATH`:

```bash
p4c --version
simple_switch_grpc --version
ip -V
tc -V
ping -V
sysctl --version
```

Rendering topology diagrams as SVG, PNG or PDF requires Graphviz (`sudo apt install graphviz`). Exporting DOT files does not require Graphviz.

## Register access { #register-access }

The [single-switch](../examples/int.md) and [multi-hop INT examples](../examples/int-multi-hop.md) write switch IDs to registers. Use [BMv2 1.15.9](https://github.com/p4lang/behavioral-model/releases/tag/1.15.9) or later with [PI 0.1.7](https://github.com/p4lang/PI/releases/tag/v0.1.7) or later. When upgrading PI from source, rebuild `simple_switch_grpc` after installing PI.

Both clients read and write registers through P4Runtime `RegisterEntry` without requiring `simple_switch_CLI`.

## Install the CLI with pipx { #install-cli }

On Ubuntu, install pipx from the system packages. For other distributions, follow the [pipx installation guide](https://pipx.pypa.io/stable/how-to/install-pipx.html) and make sure `sudo pipx --version` runs.

```bash
sudo apt install pipx
sudo pipx --version
```

Choose one set of commands based on the version reported above.

**pipx 1.6.0 or newer**

```bash
sudo pipx install --global p4net
sudo pipx list --global
```

**Older pipx versions (including 1.4.3 on Ubuntu 24.04)**

Specify the [global installation directories](https://pipx.pypa.io/stable/how-to/configure-paths.html#install-for-all-users) explicitly.

```bash
sudo PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin \
  PIPX_MAN_DIR=/usr/local/share/man pipx install p4net
sudo PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin pipx list
```

### Verify the installation

Check the P4Net version in the output of `pipx list`. Then check that `sudo` can run the CLI.

```bash
sudo p4net --help
```

These global installations put the command in `/usr/local/bin` and keep p4net and its Python dependencies in an isolated environment under `/opt/pipx`. Once the help appears, continue with [Quick Start](quickstart.md).

## Install in a project environment { #project-environments }

To import p4net in your own Python project or use additional Python dependencies in a topology, install it in the project's virtual environment.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install p4net
python -c "import p4net; print(p4net.__version__)"
```

Check that the CLI in this environment starts.

```bash
sudo .venv/bin/p4net --help
```

Follow [Quick Start](quickstart.md) to create `quickstart.py` and `port_swap.p4`. From the directory containing both files, run `sudo "$(command -v p4net)" quickstart.py`. Keep the virtual environment active so that `command -v` selects its CLI before `sudo` switches users.

For development setup, tests and documentation builds, see [Contributing](../dev/contributing.md#development-setup).

For installation and startup errors, see [Troubleshooting](../troubleshooting.md).
