# P4Net

[![CI](https://github.com/zhh2001/p4net/actions/workflows/ci.yml/badge.svg)](https://github.com/zhh2001/p4net/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/p4net.svg)](https://pypi.org/project/p4net/)
[![Python Versions](https://img.shields.io/pypi/pyversions/p4net.svg)](https://pypi.org/project/p4net/)
[![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)](https://github.com/zhh2001/p4net/blob/main/LICENSE)
[![Documentation](https://img.shields.io/badge/docs-online-blue)](https://zhh2001.github.io/p4net/)
[![Status](https://img.shields.io/badge/status-stable-green.svg)](https://zhh2001.github.io/p4net/api-stability/)

**A lightweight Python framework for P4 network experiments on Linux.**

P4Net integrates topology definition, P4 compilation, network orchestration, pipeline deployment, control-plane programming, and experiment execution into a unified workflow for programmable data plane research, education, and development.

[English documentation](https://zhh2001.github.io/p4net/) | [中文文档](https://zhh2001.github.io/p4net/zh/) | [Changelog](https://zhh2001.github.io/p4net/changelog/)

## Why P4Net

P4Net is designed from the ground up for programmable data planes rather than extending traditional OpenFlow-based network emulation frameworks. It builds directly on Linux network namespaces, virtual Ethernet interfaces, BMv2, and P4Runtime, without relying on Mininet, OpenFlow, Open vSwitch, or Docker.

- **P4-native architecture.** Treat the forwarding pipeline itself as an experimental variable. Define custom protocols, packet processing logic, and stateful behavior through P4.
- **Start an experiment with one command.** With p4c and BMv2 installed, `sudo p4net topology.py` compiles the P4 programs, brings up the topology, and installs the pipelines through P4Runtime.
- **Integrated control plane.** Program tables, access registers, read counters, and handle PacketIn and PacketOut through the built-in client.
- **External controller integration.** Connect your own P4Runtime controller for independent control-plane development. See [Using an external controller](https://zhh2001.github.io/p4net/cli/#using-an-external-controller).
- **Interactive experimentation.** Inspect and program switches, execute host commands, and diagnose network behavior through a unified CLI.
- **Reusable experiment setups.** Use the same topology and `setup(net)` function for interactive debugging and automated Python tests.
- **Concurrent switch programming.** Configure multiple switches from one Python event loop. The [async example](https://zhh2001.github.io/p4net/examples/async-concurrent/) installs nine forwarding entries on three BMv2 switches.
- **Flexible network conditions.** Configure IPv4 and IPv6 connectivity, directional bandwidth, delay, jitter, packet loss, and switch-port traffic capture.

See the [architecture documentation](https://zhh2001.github.io/p4net/architecture/) for the underlying design and implementation.

## Requirements

- Linux kernel 5.4 or later
- Python 3.10 or later
- BMv2 (`simple_switch_grpc` with PI and gRPC support)
- P4 compiler (`p4c`) for local P4 compilation
- Required [Linux networking tools](https://zhh2001.github.io/p4net/getting-started/installation/#required-external-tools)
- Root privileges for network orchestration

P4Net 2.0 runs with or without Thrift. Both clients [access registers over P4Runtime](https://zhh2001.github.io/p4net/getting-started/installation/#register-access), which requires BMv2 1.15.9 or later with PI 0.1.7 or later. On a Thrift-enabled build, [`s1 cli`](https://zhh2001.github.io/p4net/cli/#switch-cli) opens the optional `simple_switch_CLI`.

Upgrading from 1.x? Remove `thrift_address` from client constructors and `thrift_port` from switch definitions. See the [2.0 migration guide](https://zhh2001.github.io/p4net/api-stability/#register-migration) for the keyword-only arguments and topology snapshot changes.

## Installation

Follow the [installation guide](https://zhh2001.github.io/p4net/getting-started/installation/) to set up p4c, BMv2 and the p4net CLI.

See [Contributing](https://zhh2001.github.io/p4net/dev/contributing/) to set up an editable checkout, install development tools, or build the documentation from [`docs/`](https://github.com/zhh2001/p4net/tree/main/docs).

## Quick Start

### Run the CLI example

After installing the CLI globally with pipx, clone the repository and start the two-host example.

```sh
git clone https://github.com/zhh2001/p4net.git
cd p4net
sudo p4net examples/quick_start/quick_start.py
```

At the `p4net>` prompt, run `pingall`. It reports `2/2 succeeded`. Enter `exit` to stop the network.

The CLI loads the module-level `topology` and calls `setup(net)` if the file defines it. The [example README](https://github.com/zhh2001/p4net/blob/main/examples/quick_start/README.md#as-a-self-contained-script) also shows how to run the bundled example directly with Python.

### Use the Python API

Save this as `demo.py` in the repository root. The bundled P4 program forwards frames between switch ports 1 and 2.

```python
from pathlib import Path

from p4net import Network
from p4net.topo import Topology

p4_src = Path(__file__).resolve().parent / "examples" / "quick_start" / "quick_start.p4"
topo = Topology()
h1 = topo.add_host("h1", ip="10.0.0.1/24", mac="00:00:00:00:00:01")
h2 = topo.add_host("h2", ip="10.0.0.2/24", mac="00:00:00:00:00:02")
s1 = topo.add_switch("s1", p4_src=p4_src)
topo.add_link(h1, s1, port_b=1)
topo.add_link(h2, s1, port_b=2)

with Network(topo) as net:
    print(net.pingall())
```

From the repository root, install p4net into a virtual environment and run the script.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install p4net
sudo .venv/bin/python demo.py
```

The script prints `{('h1', 'h2'): True, ('h2', 'h1'): True}` and stops the network.

## Examples

- [`examples/quick_start/`](https://github.com/zhh2001/p4net/tree/main/examples/quick_start) — minimal two-host network with a hardcoded port-swap pipeline.
- [`examples/l3_forwarding/`](https://github.com/zhh2001/p4net/tree/main/examples/l3_forwarding) — runtime-programmed IPv4 LPM with static ARP.
- [`examples/cpu_punt/`](https://github.com/zhh2001/p4net/tree/main/examples/cpu_punt) sends host packets to the controller and shows how to listen for PacketIn and send PacketOut from the CLI.
- [`examples/dual_stack/`](https://github.com/zhh2001/p4net/tree/main/examples/dual_stack) — two hosts carrying both IPv4 and IPv6.
- [`examples/asymmetric_link/`](https://github.com/zhh2001/p4net/tree/main/examples/asymmetric_link) — per-direction `delay` shaping.
- [`examples/ipv6_lpm/`](https://github.com/zhh2001/p4net/tree/main/examples/ipv6_lpm) — runtime-programmed IPv6 LPM forwarding.
- [`examples/int/`](https://github.com/zhh2001/p4net/tree/main/examples/int) adds a 14-byte in-band network telemetry (INT) header to forwarded IPv4 packets and decodes it at the receiving host.
- [`examples/int_multi_hop/`](https://github.com/zhh2001/p4net/tree/main/examples/int_multi_hop) — two switches each add a telemetry header to forwarded IPv4 packets, and the listener decodes both.
- [`examples/async_concurrent/`](https://github.com/zhh2001/p4net/tree/main/examples/async_concurrent) — three-switch mesh with IPv4 forwarding entries installed concurrently using `AsyncP4RuntimeClient`.

## License

Apache-2.0.
