---
description: Upgrade to P4Net 2.0, update switch and controller arguments, and verify P4Runtime register access and the optional BMv2 CLI.
---

# Upgrade to P4Net 2.0

Keep your existing `read_register()` and `write_register()` calls. Both clients now access registers through P4Runtime. They no longer invoke `simple_switch_CLI` or retry failed requests over Thrift.

## 1. Check the tools your experiment needs

- **Register access** requires BMv2 1.15.9 or later with PI 0.1.7 or later. Upgrading the Python package alone cannot add support to the switch. See the [toolchain instructions](getting-started/installation.md#register-access).
- **Manual switch inspection** with `simple_switch_CLI` requires a Thrift-enabled BMv2 build and the CLI on the experiment's `PATH`. You can disable Thrift if you use only P4Runtime.

## 2. Upgrade your existing installation

Choose the commands that match your installation. For a new environment, follow [Installation](getting-started/installation.md).

**Global pipx installation** (pipx 1.6.0 or newer)

```bash
sudo pipx upgrade --global p4net
sudo pipx list --global
```

**Older pipx** (originally installed under `/opt/pipx`)

```bash
sudo PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin \
  PIPX_MAN_DIR=/usr/local/share/man pipx upgrade p4net
sudo PIPX_HOME=/opt/pipx PIPX_BIN_DIR=/usr/local/bin pipx list
```

**Project virtual environment** (from the project directory)

```bash
.venv/bin/python -m pip install --upgrade p4net
.venv/bin/python -c "import p4net; print(p4net.__version__)"
```

## 3. Update topology and controller code { #arguments }

When upgrading from 1.x, check the calls below. The removed arguments and keyword-only changes took effect in 2.0 without the usual two-minor-release warning period.

| Interface | Change |
| --- | --- |
| `Topology.add_switch()`, `P4Switch`, `BMv2Switch` | Remove `thrift_port`. Keep `grpc_port` if you need a fixed P4Runtime port. |
| Direct `P4Switch` construction | Pass `cpu_port`, `log_level` and `pcap_enabled` by keyword. |
| `P4RuntimeClient`, `AsyncP4RuntimeClient` | Remove `thrift_address`. |
| Direct `AsyncP4RuntimeClient` construction | Pass an explicit election ID by keyword as `election_id=(high, low)`. |

Pass existing topology snapshots directly to `Topology.from_dict()`. It ignores the old `thrift_port` field. Subsequent calls to `to_dict()` omit it.

`Network` automatically allocates CLI ports on Thrift-enabled switches, avoiding all planned gRPC ports. When launching multiple `BMv2Switch` instances directly, collect all gRPC ports in a set named `ports` before starting any switch. Pass that same set to each `start(reserved_ports=ports)` call. The switch adds its allocated CLI port to the set.

## 4. Verify registers and the CLI { #register-migration }

Run the [single-switch INT example](examples/int.md) and look for `switch=1` in the listener output. To check the value in Python, use the [synchronous register example](examples/int.md#register-check) or the [async example](async-client.md#async-registers). A backup controller can read registers. Writes require primary status.

Replace hard-coded Thrift ports with `net.switch("s1").bmv2.thrift_port`. This read-only property returns the current CLI port or `None` when unavailable. Read it again after a restart. In an interactive session, use [`s1 cli`](cli.md#switch-cli) directly.

If you see `UNIMPLEMENTED` or `NotPrimaryError`, check the switch and controller using [register troubleshooting](troubleshooting.md#register-errors).
