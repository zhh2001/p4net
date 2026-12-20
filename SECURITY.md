# Security Policy

## Reporting a vulnerability

Please report suspected security issues privately by email to
`1652709417@qq.com`. Do not file public issues for unreported
vulnerabilities.

**Expected response window:**

- Acknowledgment within 14 days of receipt.
- Fix or coordinated-disclosure timeline within 90 days, depending on
  complexity.

PGP key: not currently published. If you need an encrypted channel
before disclosing, request one in your initial email and the maintainer
will provide a key.

## Scope

p4net is research and laboratory software. It is not intended for
production network deployment, and no guarantees are made about its
suitability for such use.

That said, p4net runs as root on the host machine and orchestrates
real network namespaces, real veth devices, real `tc` queueing
disciplines, and real BMv2 processes. Operational mistakes can affect
the host's networking stack. The sections below document the
privilege model and trust boundaries so that operators can reason
about the attack surface.

## Privilege model

Run experiments with `sudo` as shown in the
[installation guide](https://zhh2001.github.io/p4net/getting-started/installation/).
Defining a topology and compiling a P4 program can use a regular account.

Starting a network creates Linux network namespaces and configures veth
interfaces and traffic control. p4net also runs `ip netns exec` to execute
commands inside the host namespaces. Linux checks `CAP_SYS_ADMIN` when
creating or entering a network namespace, `CAP_NET_ADMIN` when configuring
interfaces and traffic control, and `CAP_NET_RAW` when opening raw packet
sockets for BMv2. These checks apply to the processes performing the
operations, including subprocesses launched by p4net.

## Trust boundaries

- **`topology.py` is arbitrary Python.** It runs in your user
  context (or root, when invoked under `sudo`). Trust topology
  files the same way you trust any Python script — review before
  executing topologies received from third parties.
- **P4 source files** are processed by `p4c`, which has its own
  sandboxing characteristics. p4net does not isolate `p4c`; the P4
  ecosystem is responsible for compiler-level safety. For p4c
  vulnerabilities, see the
  [p4lang/p4c security policy](https://github.com/p4lang/p4c/security).
- **P4Runtime gRPC** binds to `127.0.0.1` by default and uses an
  unencrypted connection. Use an authenticated, encrypted channel if you
  forward this traffic across hosts.
- **BMv2 Thrift** listens on all IPv4 interfaces in the switch process's
  network namespace when compiled in. P4Net 2.0 selects a dynamic
  port at startup. Commands on this port bypass
  P4Runtime arbitration. Build BMv2 without Thrift if you do not need
  `simple_switch_CLI`. Otherwise, isolate the experiment in its own network
  namespace or restrict access with a firewall.
- **The compiler cache directory** (`~/.cache/p4net/compiler/`) is
  written under the invoking user's home. Do not share the cache
  across users — it is keyed by source content hash but does not
  attest who produced an entry.

## Supported versions

| Version | Status                                                       |
| ------- | ------------------------------------------------------------ |
| 2.x     | Supported. Security fixes shipped as patch releases.         |
| 1.x     | Supported. Security fixes shipped as patch releases.         |
| 0.2.x   | Security fixes only, until 2026-12-31.                       |
| 0.1.x   | Unsupported.                                                 |

Patch and minor releases follow the deprecation policy described in
the [API Stability page](https://zhh2001.github.io/p4net/api-stability/).
