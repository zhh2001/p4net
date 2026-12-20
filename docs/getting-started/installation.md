---
description: Install the Linux tools and the p4net CLI, or set up p4net in a Python project.
---

# Installation

Install the Linux tools first. For the CLI tutorials, install p4net globally with pipx so that `sudo p4net` works. The Python package does not include the P4 compiler or BMv2.

## System requirements

- Linux with kernel 5.4 or newer.
- Python 3.10 or newer.
- Root privileges to run a network, including creating network namespaces, configuring links and starting switches. Defining a topology and compiling P4 programs can use your regular account.

## Install the external tools { #required-external-tools }

On Ubuntu, install the Python environment tools and Linux network utilities:

```bash
sudo apt update
sudo apt install python3-venv python3-pip iproute2 iputils-ping procps
```

Install the P4 compiler and BMv2 using their upstream instructions. If you run P4Net with an [external controller](../cli.md#using-an-external-controller) and already have the compiled pipeline files, the machine running P4Net can skip installing `p4c`.

- **p4c**: follow the [packaged installation instructions](https://github.com/p4lang/p4c#installing-packaged-versions-of-p4c), or build it from source. The installation must include the BMv2 backend and the `core.p4` and `v1model.p4` headers.
- Build **BMv2** using the [`simple_switch_grpc` instructions](https://github.com/p4lang/behavioral-model/blob/1.15.9/targets/simple_switch_grpc/README.md#dependencies-and-build-steps). Build PI with Protobuf/gRPC support first. Choose the BMv2 build for your P4Net version.

    - **P4Net 2.0** checks only the gRPC listener. Use `./configure --with-pi --without-thrift` for P4Runtime alone. For manual inspection with [`s1 cli`](../cli.md#switch-cli), use `./configure --with-pi --with-thrift` and install `simple_switch_CLI` on the experiment's `PATH`. P4Net automatically detects support from `simple_switch_grpc --help` and requests a dynamic port on Thrift builds.
    - **P4Net 1.x** requires a Thrift-enabled BMv2 build. With Autotools, use `./configure --with-pi --with-thrift`. The first switch defaults to gRPC port 50051 and Thrift port 9090.

p4net uses these commands:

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

The [single-switch](../examples/int.md) and [multi-hop INT examples](../examples/int-multi-hop.md) set switch IDs with the synchronous client. Check which P4Net version you are running.

- **P4Net 2.0** uses P4Runtime `RegisterEntry` for both synchronous and asynchronous register access. Use [BMv2 1.15.9](https://github.com/p4lang/behavioral-model/releases/tag/1.15.9) or later with [PI 0.1.7](https://github.com/p4lang/PI/releases/tag/v0.1.7) or later. When building from source, install PI first, then rebuild `simple_switch_grpc`. Neither client needs `simple_switch_CLI`. With Thrift enabled, you can also [inspect registers with the BMv2 CLI](../examples/int.md).
- **P4Net 1.x** introduced register access in 1.2.0. These releases use `simple_switch_CLI` over Thrift. The tool must be on the experiment's `PATH`. When constructing a 1.x client yourself, pass `thrift_address=(host, port)`. The clients provided by `Network` already have this address.

## Install the CLI with pipx { #install-cli }

On Ubuntu, install pipx from the system packages. For other distributions, follow the [pipx installation guide](https://pipx.pypa.io/stable/how-to/install-pipx.html) and make sure `sudo pipx --version` runs.

```bash
sudo apt install pipx
sudo pipx --version
```

With pipx 1.6.0 or newer, pass `--global` after `install`.

```bash
sudo pipx install --global p4net
sudo pipx list --global
```

With older pipx versions, such as pipx 1.4.3 in Ubuntu 24.04's default repositories, specify the same [global installation directories](https://pipx.pypa.io/stable/how-to/configure-paths.html#install-for-all-users) explicitly.

```bash
sudo PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin \
  PIPX_MAN_DIR=/usr/local/share/man pipx install p4net
sudo PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin pipx list
```

## Verify the installation

Check the P4Net version shown by `pipx list`. If you have 1.x, review the [2.0 migration guide](../api-stability.md#register-migration) before upgrading. Then check that `sudo` can find and run the CLI.

```bash
sudo p4net --help
```

pipx places the command in `/usr/local/bin` by default and keeps p4net and its Python dependencies in an isolated environment under `/opt/pipx`. Once the help appears, continue with [Quick Start](quickstart.md).

## Install in a project environment { #project-environments }

To import p4net in your own Python project or use additional Python dependencies in a topology, install it in the project's virtual environment.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install p4net
python -c "import p4net; print(p4net.__version__)"
```

With this environment active, use its p4net entry point when following a CLI example.

```bash
sudo "$(command -v p4net)" quickstart.py
```

`command -v` selects the CLI from the active environment before `sudo` switches users. The same CLI is available through `sudo "$(command -v python)" -m p4net quickstart.py`.

For development setup, tests and documentation builds, see [Contributing](../dev/contributing.md#development-setup).

For installation and startup errors, see [Troubleshooting](../troubleshooting.md).
