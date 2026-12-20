---
description: P4Net's design choices, package responsibilities, network lifecycle, and packet path.
---

# Architecture

P4Net describes topologies in Python and runs hosts and BMv2 switches on Linux. The code is organized into packages for topology definitions, P4 compilation, system resources, control-plane operations, orchestration, and the CLI.

## P4-native architecture

Traditional OpenFlow workflows configure forwarding behavior already implemented by the switch. The switch's pipeline determines the available match fields, actions, and packet processing. P4 makes the data plane itself programmable. Developers can define packet formats, parsers, match-action tables, state handling, and forwarding logic in the P4 program.

P4Net uses BMv2 and P4Runtime to bring P4 compilation, pipeline deployment, and control-plane configuration into one workflow. You can change the P4 source and test new packet processing on the same topology. The in-band telemetry example defines a 14-byte header in P4 and fills it with data such as the egress port and queue depth during forwarding. The packet processing comes from the P4 program and runs on standard BMv2. See the [INT example](examples/int.md).

P4Net keeps the traditional OpenFlow and Open vSwitch (OVS) stack outside its architecture. Its topology API, CLI, and network orchestration are independent of Mininet. You specify P4 source files and BMv2 ports directly in the topology. P4Net binds the interfaces and manages switch processes, saving you from writing a separate switch adapter. Linux network namespaces isolate hosts directly, so there is no need to install Docker, prepare container images, or configure container networks. Interactive debugging and automated tests can share the same topology and setup code.

## Layered architecture

```mermaid
flowchart TB
    CLI[p4net.cli<br/>Shell and commands]
    NET[p4net.network<br/>Network lifecycle]
    CTL[p4net.control<br/>P4Runtime clients and codecs]
    CMP[p4net.compiler<br/>p4c and artifact cache]
    TPO[p4net.topo<br/>Topology descriptions]
    RT[p4net.runtime<br/>Namespaces, veth, tc, BMv2]
    CLI --> NET
    CLI --> TPO
    CLI --> CTL
    NET --> CTL
    NET --> CMP
    NET --> TPO
    NET --> RT
```

The arrows show the main calls between packages. `network` creates and releases runtime resources, then gives the CLI and user code access through running-node handles. The CLI also uses control-plane codecs to display field values. `control` communicates with the switch's P4Runtime server; it does not manage the BMv2 process. The packages also share the `P4NetError` base class from `runtime.exceptions`.

## Package organization

### `p4net.runtime`

This package provides the Linux and process operations used by the orchestrator:

- `NetworkNamespace` creates and removes namespaces through `pyroute2`. Its `exec()` and `popen()` methods run commands through `ip netns exec`.
- `VethPair` creates interfaces, moves either end into a namespace, and configures addresses, MAC, MTU, and link state through `pyroute2`.
- `apply_netem()` uses `tc qdisc replace` to set egress delay, jitter, loss, and rate. `clear_qdisc()` removes the root qdisc and accepts an already absent qdisc.
- `BMv2Switch` starts `simple_switch_grpc`, builds its arguments, and manages its log file and shutdown. `wait_until_ready()` checks that the child is alive and owns its gRPC listener. A listener owned by another process is a startup error.
- `NSProcess` wraps a child process started by `NetworkNamespace.popen()`. `close()` marks the wrapper as closed in `repr()`. When used in a `with` block, `NSProcess` stops a running child and waits for it on exit.
- `disable_ipv6()` and `enable_ipv6()` configure IPv6 sysctls for an interface in the selected namespace. Passing `None` uses the caller's network namespace.

These objects manage individual resources. `Network` determines their creation and cleanup order. See the [runtime API](api/runtime.md).

`apply_netem()` fully matches rate, delay and jitter strings before running `tc`. Numbers use ASCII digits `0` through `9` and directly precede an ASCII unit, such as `1ms` or `10mbit`. Unit names are case-insensitive. Whitespace, non-ASCII digits or non-ASCII units raise `TcError` without changing the existing qdisc.

BMv2 startup timeouts must be finite positive integers or floats, excluding `bool`. This applies to both `BMv2Switch(startup_timeout=...)` and `wait_until_ready(timeout=...)`; invalid values raise `ValueError`. Omitting the wait timeout or passing `None` uses the constructor's timeout, which defaults to 10 seconds. An invalid wait timeout leaves the running process unchanged.

For non-ASCII interface names, `VethPair` creates temporary ASCII names and assigns the requested names after udev has processed the devices. When udev is active, `udevadm` must be on `PATH`; creation waits up to five seconds for its rules to finish. Waiting or naming failures remove the pair by interface index.

`VethPair(..., namespace_a=..., namespace_b=...)` places each endpoint in its configured namespace at creation. With `None`, the endpoint stays in the caller's network namespace. Host endpoints move under temporary names and receive their requested names in the same kernel request. A failed placement removes the pair through an endpoint whose location is known.

Destroying a pair clears its current namespace positions and retains its creation targets. Recreating the same object uses the constructor's namespace settings. Moving an endpoint does not change where it will be created next time.

### `p4net.topo`

`Host`, `P4Switch`, `LinkEndpoint`, and `Link` are frozen data classes. They describe addresses, switch configuration, link endpoints, and impairments. `Topology` is a mutable builder that collects these descriptions, validates them, serializes them, and exports Graphviz diagrams. Building a description creates no network resources.

Host ports are assigned from 0, switch ports from 1. Automatic allocation skips the switch's configured CPU port, which is reserved for controller traffic. Assigning it explicitly to a link reports a `TopologyError`; `Topology.validate()` also rejects this conflict in imported topologies. Generated interface names have the form `<node>-eth<port>`. Names longer than Linux's 15-byte limit are rejected.

Port numbers must be `int` values, excluding `bool`. Host ports must be non-negative. Switch data ports range from `0` to `510`, and CPU ports from `1` to `510`. Switch port `0` remains available through explicit assignment. Automatic switch allocation uses ports `1..510`, skips the CPU port, and reports a `TopologyError` when exhausted. Invalid port values are rejected without converting strings or floats. Imported switch data ports are also checked by `Topology.validate()`.

Switch `device_id` and `grpc_port` also require `int` values, excluding `bool`. Device IDs range from `0` to `2147483647`. gRPC ports range from `1024` to `65535`. Passing `None` to `Topology.add_switch()` selects automatic assignment. Invalid types report a `TopologyError` at construction, including when loading a topology from a dictionary.

Switch `log_level` accepts the lowercase strings `trace`, `debug`, `info`, `warn` and `error`, with `info` as the default. Invalid types or values raise `TopologyError` when constructing descriptions, including through `from_dict()`, or `ValueError` when constructing `BMv2Switch` directly.

Switch `pcap_enabled` accepts only `True` or `False` and defaults to `True`. Other types raise `TopologyError` when constructing descriptions, including through `from_dict()`. Packet capture also requires a directory supplied through `Network(pcap_dir=...)`.

Host and switch names must be 1 to 12 ASCII characters, starting with a letter and using only letters, digits, `_` or `-` thereafter. The whole string is checked, so whitespace and trailing newlines raise `TopologyError` when constructing descriptions, including through `from_dict()`. Accepted names keep their original case.

Node names must be unique across hosts and switches. Node keys in `hosts` and `switches` must match each description's `name`, including nodes without links. `from_dict()` preserves both values, and `validate()` reports duplicate names or mismatches without changing the snapshot.

`Link` requires each endpoint `node` reference to be a non-empty string. `from_dict()` checks this when constructing links and does not convert other types. Unknown string references are preserved and reported by `validate()`.

`Topology.from_dict()` restores endpoint ports as stored. If an endpoint's `port` is omitted or `None`, `Topology.validate()` reports a `TopologyError` naming the link, endpoint and node. Network startup performs this check before compilation or network resource creation. Explicit port `0` is valid.

`Topology.from_dict()` also restores interface names as stored. `Topology.validate()` rejects a missing, `None` or empty `iface_name`, identifying the link, endpoint and node. Valid custom names are preserved.

Interface names must be unique within each final namespace. Each host has its own namespace. All switches share the namespace of the process running P4Net. Different namespaces may reuse a name, including both ends of one link, regardless of link declaration order. Validation rejects duplicates within one namespace and the reserved loopback name `lo` before compilation or resource creation.

Topology and runtime code use the same interface-name checks. Names must be UTF-8 strings of at most 15 bytes, cannot be `.` or `..`, and cannot contain whitespace, `/`, `:` or NUL. Invalid names report a `TopologyError` during topology validation or a `ValueError` when constructing a `VethPair`. For example, `界界界界界` uses 15 bytes and passes name validation; adding another `界` exceeds the limit.

Host addresses, default gateways and link address overrides accept only strings or `None`. Other types raise `TopologyError` when constructing `Host` or `LinkEndpoint`, including through `from_dict()`, without automatic conversion. Valid strings keep their original form, including bare addresses without a prefix length.

MAC fields accept only strings or `None`, using exactly six colon-separated hexadecimal octets without surrounding whitespace or newlines. Invalid types or formats raise `TopologyError` when constructing descriptors, including through `from_dict()`. Accepted strings keep their original case. Endpoint MAC overrides apply to both hosts and switches.

Address collision checks use the same address selection as network startup. A link endpoint's `ip` or `ip6` overrides the host default for that address family. Without an override, only the host's first declared link inherits its default. Overridden defaults and defaults on hosts without links do not participate in collision checks. The topology data is preserved.

Different hosts cannot use the same effective IP address, regardless of prefix length. Different IP addresses with overlapping subnets are allowed, as is reusing an address on multiple interfaces of the same host.

IPv4 and IPv6 addresses belong to host endpoints. On P4 switch data ports, omit `ip` and `ip6` or set them to `None`. `from_dict()` preserves address fields from snapshots. `validate()` rejects addresses on switch endpoints before compilation or network resources are created.

Link `mtu` accepts an integer from `68` to `65535`, excluding `bool`, or `None`. Invalid types and out-of-range values raise `TopologyError` when constructing a link, including through `add_link()` and `from_dict()`. Omitting MTU or passing `None` leaves the interface default unchanged.

Link impairments have three forms: symmetric values, per-direction values such as `delay_a_to_b`, and additions such as `delay_a_to_b_extra`. An addition requires a symmetric base. For example, `delay="100ms"` with `delay_a_to_b_extra="100ms"` gives 200 ms from `a` to `b` and 100 ms from `b` to `a`. A symmetric value cannot be combined with its direct per-direction override.

Construction checks field values and parameter combinations. `Topology.validate()` additionally checks endpoint references, self-links, port and device-ID collisions, gRPC port collisions, interface names, and host address conflicts. Network startup calls it unless `unsafe=True`. The CLI also validates before `topology graph`.

Link loss percentages accept finite integers or floats, excluding `bool`, or `None`. Symmetric and per-direction values range from `0` to `100`; directional additions must be non-negative and require a symmetric base. A base plus addition exceeding `100` is an error. Invalid types or non-finite values raise `TopologyError` at construction, including through `add_link()` and `from_dict()`. Direct `apply_netem(loss_pct=...)` calls use the same numeric types and `0..100` range, raising `TcError` before running `tc`.

The builder remains mutable after startup. Editing it does not change running resources. See [topology changes](known-limitations.md#4-live-topology-mutation-not-supported) and the [topology API](api/topo.md).

### `p4net.compiler`

`P4Compiler` runs `p4c -E` before every cache lookup. The key includes the absolute source path, source bytes, preprocessed input, architecture, compiler version, and argument list. A cache hit reuses the BMv2 JSON and P4Info. On a miss, `p4c -e` compiles the same preprocessed snapshot used for the key.

The default cache is `~/.cache/p4net/compiler/`. Each `CompileResult` records the artifact paths, source hash, compiler version, and whether backend compilation was skipped. See the [compiler API](api/compiler.md).

### `p4net.control`

`P4RuntimeClient` provides synchronous connection, arbitration, pipeline installation, table operations, counters, multicast groups, and PacketIn/PacketOut. `AsyncP4RuntimeClient` uses `grpc.aio` for awaited RPC operations and async packet handling. In the 2.0 development checkout, both clients use P4Runtime `RegisterEntry` over their existing gRPC connections. Each client writes with its own election ID.

`P4InfoIndex` resolves names, IDs, match types, bit widths, and controller metadata. The codec functions encode values and format decoded matches. The formatters use IPv4 for 32-bit fields, MAC for 48-bit fields, IPv6 for 128-bit fields, and decimal for other widths.

`Network` supplies its synchronous clients with a millisecond timestamp as the high part of the election ID. A directly constructed `P4RuntimeClient` defaults to `(1, 0)`. P4Runtime arbitrates primary status separately for each device and role. See the [async client guide](async-client.md#connections-and-primary-status) for explicit election IDs.

When the synchronous StreamChannel ends or fails, the client clears its connection state and closes the channel. Call `connect()` on the same client to reconnect. Lifecycle calls wait for channel cleanup already in progress. A write or pipeline update rejected with `PERMISSION_DENIED` raises `NotPrimaryError`; the connection remains available for reads.

See the [control-plane API](api/control.md).

### `p4net.network`

`Network(topology)` manages the resources for a topology. By default, `start()` takes the following steps.

1. Validate the topology unless `unsafe=True`, check that each switch has a `p4_src`, and prepare log and optional capture directories.
2. Compile each switch's P4 source.
3. Register the network for process-exit cleanup. On the main thread, also install handlers for SIGINT, SIGTERM, and SIGHUP with its default disposition.
4. Create a namespace for each host and bring up its loopback interface.
5. Create veth pairs. For links attached to BMv2, disable transmit checksum offload on both ends so that frames enter the switch with complete checksums. Move host ends into their namespaces, configure IPv6 settings, addresses, MAC, MTU, and link state, then apply directional impairments.
6. Add configured IPv4 and IPv6 default routes.
7. Start switches in order and wait for each process to own its gRPC listener. For Thrift builds, select each CLI port from the kernel's available ports, excluding all configured gRPC ports and previously assigned CLI ports. BMv2 can open the CLI listener after gRPC is ready.
8. Connect one synchronous P4Runtime client per switch and install its pipeline.
9. Wait for configured IPv6 addresses to finish duplicate address detection, with a five-second budget shared by all hosts. A duplicate address or an expired wait fails startup.
10. Create the `RunningHost` and `RunningSwitch` handles exposed by `host()`, `switch()`, `hosts`, and `switches`.

With `external_controller=True`, `p4_src` is optional, `start()` skips steps 2 and 8, and BMv2 starts without a pipeline. The external controller handles arbitration and pipeline installation. See [Using an external controller](cli.md#using-an-external-controller).

A failed startup reports the original error and attempts to release the resources already created. Rollback failures are logged, and `stop()` or `astop()` can retry pending cleanup. `await net.astart()` registers cleanup on the calling thread before submitting the startup work to a worker thread. Use the main thread's event loop for automatic signal handling. Cancellation and concurrent shutdown both wait for the startup worker and cleanup.

`RunningHost` exposes namespace commands and connectivity checks. `RunningSwitch` exposes the BMv2 process in either mode. In the default mode, it also exposes the compilation result, connected synchronous client, and a lazily created async client. Connect the async client before use.

`await net.astop()` waits for cleanup, including disconnecting cached async clients on their owning event loops. Keep those loops running until shutdown finishes. Inside an event loop, `stop()` starts background cleanup and returns. Outside an event loop, it waits for cleanup. See the [async lifecycle guide](async-client.md#shutting-down-a-network).

See the [network API](api/network.md).

### `p4net.cli`

The command entry point loads a Python file containing a `topology` object, starts its network, and calls an optional `setup(net)` function. It then starts the interactive shell or waits for a signal with `--no-shell`.

`CommandDispatcher` parses and executes commands against the running network. `P4NetShell` adds history, completion, Ctrl-C to cancel the current input, and Ctrl-D to leave the shell. The `topology graph` command exports the description as DOT or renders it with Graphviz.

See the [CLI guide](cli.md) and [CLI API](api/cli.md).

## Design principles

### Network namespaces for hosts and switches

Each host has its own network namespace. BMv2 shares the network namespace of the process running P4Net, normally the system's root network namespace. The switch-side veth interfaces stay in that namespace, including both ends of switch-to-switch links.

The control clients reach the switch through `127.0.0.1:<grpc_port>`. The switch forwards experiment traffic through its attached interfaces. This separates the host network stacks while keeping control-plane connections local. Topology validation catches service-port collisions within a description; BMv2 startup also detects listeners owned by other processes.

### Running namespace commands

Host commands use `subprocess.run()` or `subprocess.Popen()` with `ip netns exec <name> <argv>`. The external `ip` program enters the namespace before executing the requested command. p4net does not use `pyroute2.NSPopen` for this path or supply a Python `preexec_fn`.

This avoids running a Python namespace helper between process creation and command execution in an application that already has P4Runtime threads. Python documents the [threading restriction on `preexec_fn`](https://docs.python.org/3/library/subprocess.html#popen-constructor). Namespace creation, interface setup, and listener inspection still use `pyroute2`.

### Content-addressed compiler cache

Changes to included headers, macro expansion, or headers selected through `-I` affect the preprocessed input and therefore the cache key. A missing include fails preprocessing even if older artifacts exist. Changing only a file's timestamp can still yield a cache hit.

Preprocessing and backend compilation run outside the cache lock. Concurrent calls compile into separate staging directories. A directory lock protects the final artifact check and publication. Missing or empty JSON/P4Info artifacts cause a rebuild. `force=True` retains the previous entry until the new artifacts are ready, then replaces it under the lock and restores it if publication fails.

### Resource cleanup

Cleanup runs when a `with Network(...)` block exits, at normal process exit, on SIGTERM, or through an explicit `stop()`/`astop()` call. SIGINT also triggers cleanup outside the interactive shell. With the default SIGHUP disposition, closing the terminal triggers cleanup. In a running main-thread event loop, signal handling awaits `astop()` before restoring the previous handler and redelivering the signal. Outside an event loop, it uses synchronous cleanup.

The cleanup order is:

1. User processes tracked by `Network`, including terminals opened with `net.xterm()`.
2. Cached async P4Runtime clients, followed by synchronous clients.
3. BMv2 processes. `BMv2Switch.stop()` sends SIGTERM and waits 5 seconds by default before escalating to SIGKILL.
4. Veth pairs, then host namespaces.
5. Cleanup registry entries and running-node handles.

When a P4Runtime channel still needs to close, the network stays registered for cleanup at process exit or on a signal. Async channels close on their owning event loops. If a scheduling error, cancellation, or close error leaves an async channel open, retry shutdown before restarting.

If shutdown fails to stop an interactive host command or a terminal opened with `net.xterm()`, `Network` finishes the remaining cleanup and raises `NetworkError` with the process ID. It keeps the process handle so the next `stop()` or `astop()` call can retry.

`BMv2Switch.stop(timeout=...)` requires a finite positive integer or float, excluding `bool`. Invalid values raise `ValueError` before checking process state or sending signals, including when the process has not started or has already exited. Valid calls retain the normal cleanup and repeated-call behavior.

If a BMv2 process fails to stop, `Network` finishes the remaining cleanup and raises `NetworkError` naming the affected switch. It keeps the process handle for a retry. Call `net.stop()` or `await net.astop()` again to finish cleanup before restarting the network.

If deleting a veth pair fails, `Network` raises `NetworkError` naming the interfaces. It keeps the pair and its host namespaces for a retry and cleans up unrelated resources. Retry shutdown before restarting the network.

If deleting a host namespace fails, `Network` raises `NetworkError` naming the namespace and retains it for the next shutdown attempt. Other host namespaces are still cleaned up.

Repeated cleanup calls share the shutdown operation. Cleanup logs an error from one resource and continues with the others. After `fork()`, the child has an empty network registry and its own signal-cleanup state, so its cleanup does not stop the parent's networks. See the [fork limitation](known-limitations.md#1-grpc-connections-and-process-creation) for gRPC connections.

### IPv6 sysctl gating before interface up

Before bringing up a host interface, the orchestrator checks its resolved IPv6 address. Without one, it sets `disable_ipv6=1`. With one, it sets `disable_ipv6=0`, `accept_ra=0`, and `autoconf=0`, then configures the address and brings the interface up.

The latter settings disable router-advertisement processing and SLAAC. Link-local address generation has a separate kernel setting, `addr_gen_mode`; p4net leaves it unchanged. An IPv6-enabled interface can therefore also acquire a link-local address. See the [Linux IPv6 sysctl documentation](https://docs.kernel.org/networking/ip-sysctl.html#proc-sys-net-ipv6-variables).

### Directional link impairments

For a link declared with endpoints `a` and `b`, `*_a_to_b` settings apply to egress on the `a` interface. `*_b_to_a` settings apply to egress on `b`. The endpoint order determines the direction, whether the endpoint is a host or a switch.

For example, `topology.add_link(h1, s1, delay_a_to_b="200ms")` delays traffic leaving `h1`. Adding `topology.add_link(h2, s1, delay_b_to_a="20ms")` delays traffic leaving `s1` toward `h2`. Together these settings add 220 ms to traffic from `h1` to `h2`. The round-trip time (RTT) also includes forwarding, queuing, and host scheduling. The [asymmetric link example](examples/asymmetric-link.md) shows how to measure RTT with `ping`.

## Data flow walk-through

The [quick-start example](examples/quick-start.md) connects two hosts to ports 1 and 2 of one switch. Its setup function installs static ARP entries. For `h1.ping(h2)` with the default count and timeout:

1. `RunningHost.ping()` runs `ping -4 -c 1 -W 2 10.0.0.2` through `ip netns exec h1`, waiting up to three seconds before interrupting the process.
2. The host kernel sends the ICMP echo request through `h1-eth0` to the peer interface `s1-eth1`.
3. BMv2 parses the Ethernet header. The P4 ingress control selects output port 2 for input port 1.
4. The frame leaves through `s1-eth2` and reaches `h2-eth0` in the second host namespace.
5. `h2` sends the echo reply along the reverse path. The P4 program maps input port 2 to output port 1.
6. The ping command receives a reply and exits with status 0. `RunningHost.ping()` returns `True`.

The port-swap program parses only Ethernet headers. IPv4, IPv6, and ARP frames use the same forwarding path. With IPv6 host addresses configured, IPv6 ping uses `-6` and the same interfaces.

## Current scope

`Network` runs P4_16 programs with the `v1model` architecture on BMv2 `simple_switch_grpc`. It manages the experiment on one Linux machine. The built-in clients use P4Runtime to install pipelines and program tables. See [register access](getting-started/installation.md#register-access) for the requirements of each client. You can also use your own [P4Runtime controller](cli.md#using-an-external-controller).

General device management, including gNMI, gNOI, and OpenConfig support, is outside the project scope. See [known limitations](known-limitations.md) for runtime constraints and the [roadmap](roadmap.md) for proposed extensions.
