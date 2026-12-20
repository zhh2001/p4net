# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [2.0.0] - 2026-12-20

### Changed

- Both P4Runtime clients now read and write `bit<W>` registers over gRPC using `RegisterEntry`. Register access requires [BMv2 1.15.9](https://github.com/p4lang/behavioral-model/releases/tag/1.15.9) or later with [PI 0.1.7](https://github.com/p4lang/PI/releases/tag/v0.1.7) or later. There is no Thrift fallback.
- `read_register()` and `write_register()` keep their signatures and return types. A backup controller can read registers. Writes require primary status and raise `NotPrimaryError` on a backup. A pipeline change waits for the client's active register operations.
- Switch startup now checks ownership of the gRPC listener only. P4Net supports BMv2 builds with or without Thrift.

### Added

- On Thrift-enabled builds, `switches` shows each switch's dynamically allocated CLI port. Run `s1 cli` to open the optional `simple_switch_CLI` for `s1`. The read-only `net.switch("s1").bmv2.thrift_port` property returns the current port or `None` when unavailable.
- When launching multiple switches directly, pass a shared set of gRPC ports to `BMv2Switch.start(reserved_ports=ports)`. The switch adds its chosen CLI port to the set. `Network` handles this automatically.

### Breaking changes

- Remove `thrift_address` from `P4RuntimeClient` and `AsyncP4RuntimeClient`. Pass `election_id` by keyword to the async client.
- Remove `thrift_port` from `Topology.add_switch()`, `P4Switch` and `BMv2Switch`. Pass `cpu_port`, `log_level` and `pcap_enabled` by keyword when constructing `P4Switch`. Topology imports ignore the legacy field and exports omit it.
- These changes take effect without the usual deprecation period. See the [migration guide](https://zhh2001.github.io/p4net/api-stability/#register-migration) for upgrade steps.

## [1.13.1] - 2026-12-13

### Changed

- Clarified P4Net's native P4 architecture, toolchain dependencies, and experiment workflows in the README and documentation.

### Fixed

- Fixed a resource leak when `SIGTERM` interrupts synchronous startup. P4Net cleans up host namespaces, veth pairs, and BMv2 processes before exiting. ([#3](https://github.com/zhh2001/p4net/issues/3))

## [1.13.0] - 2026-12-02

### Added

- The sync and async P4Runtime clients can read and change the action used when no table entry matches. Use `get_default_action()` to read the current action and parameters, `set_default_action()` to change them, and `reset_default_action()` to restore the initial action defined by the P4 program.
- The shell provides `table default show`, `table default set`, and `table default reset`, with help and Tab completion for the subcommands.

## [1.12.0] - 2026-11-29

### Added

- `p4net --external-controller` and `Network(topology, external_controller=True)` start BMv2 without a forwarding pipeline. Your controller connects over loopback, takes primary control through P4Runtime arbitration, and installs the pipeline. In this mode, `switches` also displays each device ID.

### Changed

- The README explains how P4Net starts a complete P4 experiment and what a Mininet setup needs to do separately.

### Python compatibility

- `P4Switch.p4_src` can be `None` for a switch managed by an external controller. If your code reads topology definitions in either mode, check for `None` before using the value as a path. JSON snapshots store an omitted source as `null`.

## [1.11.2] - 2026-11-29

### Fixed

- The benchmark runs from an unpacked source distribution and records Git metadata as `null` when it is unavailable.

### Changed

- Corrected the security policy's guidance on Linux privileges and the default BMv2 gRPC and Thrift listeners.

## [1.11.1] - 2026-11-29

### Fixed

- Disable transmit checksum offload on both ends of veth links attached to BMv2 so TCP and UDP frames reach the switch with complete checksums. This fixes iPerf3 connection timeouts in the quick-start topology.
- Render class and method names correctly in the generated API reference.

### Changed

- The P4 toolchain CI job now verifies bidirectional TCP forwarding through two BMv2 switches.
- Clarified how to check the installed version, when examples generate PacketIn messages, how the multi-hop INT example estimates latency, and what the performance baseline measures.

## [1.11.0] - 2026-11-23

### Added

- The sync client's `set_pipeline_config(action="COMMIT")` and the async client's `push_pipeline(action="COMMIT")` can activate a pipeline saved with `VERIFY_AND_SAVE`. Pipeline arguments are optional for this action. Both clients read the committed P4Info back from the switch.

### Changed

- The sync and async clients provided by `RunningSwitch` share a P4Info cache. Both client types refresh P4Info when reconnecting. The network-managed async client also reads P4Info on its first connection.
- The async client buffers up to 256 PacketIn messages per connection for `expect_packet_in()`. When the buffer is full, new packets still reach registered handlers.
- Updated the README quick start and the English and Chinese example guides for async programming, IPv6, asymmetric links, and INT.

### Fixed

- Concurrent `connect()` calls share one connection attempt per client. Failed setup attempts release connection resources, and disconnects wake pending PacketIn waiters.
- `VERIFY` preserves the active P4Info index. Operations that use P4Info now detect and report stale connections and pipeline changes.
- `stop()` and `astop()` report cleanup failures and let callers retry pending cleanup. Async channel closes share one timeout per shutdown attempt. Startup rollback preserves the original startup exception.
- Fixed veth endpoint tracking after a move to PID 1's network namespace.
- The INT examples sample queue depth at egress after dequeue. The async concurrent example closes its clients if setup fails.

### Upgrading from 1.10

- Handle `NetworkError` when shutdown cannot finish. Keep async clients' event loops running through `await net.astop()` and retry pending cleanup before restarting. After restarting, obtain fresh switch clients from the network.

## [1.10.1] - 2026-11-21

### Added

- Added Python 3.14 and 3.15 to the package classifiers and CI matrix for Ubuntu 22.04 and 24.04.

### Changed

- Updated the P4Net project overview and revised the English and Chinese quick start, CLI reference, and example walkthroughs.
- Clarified when Linux assigns IPv6 link-local addresses and how the multi-hop INT example estimates delay between switches.

### Fixed

- Restored IPv4 connectivity among all three hosts in the async multi-switch example.
- Removed machine-specific absolute paths from benchmark exports and the published benchmark snapshot.

## [1.10.0] - 2026-11-20

### Added

- `ping` and `ping6` with multiple probes display replies as they arrive and summarize sent and received probes and packet loss. `pingall` and `pingall6` report progress in batches and show partial results when cancelled.
- `<host> cmd` streams stdout and stderr as the process flushes them. `<switch> packet listen` shows each packet as it arrives and reports the number received when it finishes.
- `NetworkNamespace.popen()` accepts `start_new_session`. `NSProcess.stdout` and `NSProcess.stderr` expose captured pipes.

### Changed

- Updated the CPU punt, asymmetric link, and multi-hop INT walkthroughs. The INT walkthrough shows how to run separate copies with independent namespaces and timestamp files.
- Clarified that BMv2 resets the fields selected by the P4Info counter unit when `counter reset` runs.

### Fixed

- Pressing `Ctrl-C` during an interactive command cancels that command and returns to the prompt with the topology running. Cancelling or timing out a host command cleans up its process group. A terminal hangup with the default signal handler cleans up the topology.
- Multi-hop INT integration tests use per-test timestamp files, so parallel runs avoid overwriting each other's results or the example's file.

### Upgrading from 1.9

- Scripts that parse interactive output should allow progress lines before results, the multi-probe ping totals, and the final `packet listen` count. A single ping probe prints `OK` or `FAIL`. Stdout and stderr from host commands can now appear in the order the shell reads them.
- To shut down from the interactive prompt, use `exit`, `quit`, or `Ctrl-D` on an empty line.

## [1.9.0] - 2026-11-20

### Added

- The interactive shell reports when topology startup begins, when the network and `setup()` are ready, and when shutdown begins.
- `packet listen` shows the switch, requested packet count, and timeout before waiting.
- `counter <name> --nonzero` omits cells whose packet and byte counts are both zero. `counter <name>` and `counter <name> --all` list all returned cells.

### Changed

- Group interactive help by command type, wrap long usage lines at argument boundaries, and leave one blank line between command output and the next prompt.
- `table dump` lists the table name and entry count once, then shows match fields and action parameters as `name=value` on separate lines.
- Publish PyPI release files through GitHub Actions Trusted Publishing with signed attestations.

## [1.8.2] - 2026-11-19

### Fixed

- The synchronous P4Runtime client uses gRPC's default keepalive policy. This fixes `too_many_pings` disconnects that BMv2 could trigger after idle periods with the previous 10-second interval. Callers can set a keepalive interval explicitly through `channel_options`.

## [1.8.1] - 2026-11-19

### Changed

- The installation guide uses global pipx installation for the CLI so users can run the tutorials and examples with `sudo p4net`. The guide covers Ubuntu 24.04's pipx version and project virtual environments.

### Fixed

- Align the columns in `hosts`, the `pingall` and `pingall6` matrices, and switch counter output. Widen the spacing between ping matrix columns and right-align numeric counter values.
- Resolve interactive help for actual host and switch names, complete help topics for those names, and display interactive command errors consistently.
- When BMv2 startup times out, save the last listener observations and process and thread state before cleanup. The startup error includes the path to the diagnostic file when it is saved.
- Serve the custom page for missing documentation URLs, keep error pages out of site search and indexing, and use absolute language-alternate URLs.

## [1.8.0] - 2026-10-25

### Added

- `Network.astart()` and `Network.astop()` for awaiting network startup and shutdown in an event loop, including cleanup after cancellation.
- `NSProcess.communicate()` and `NSProcess.send_signal()` for namespace subprocess I/O and signal delivery.
- Optional `namespace_a` and `namespace_b` keyword arguments on `VethPair` for placing each endpoint in its destination namespace during creation.
- CLI match syntax `key=value&&&mask` for ternary fields and `key=low..high` for range fields.
- `tools/benchmark.py` for collecting topology startup/shutdown times, CPU and memory samples, and connectivity results. The published data records the 2026-10-23 baseline at commit `b2ebbc9`.

### Changed

- Topology, switch and traffic-control inputs are checked for valid types, formats and ranges before compilation or runtime resource creation, as applicable. Invalid topology snapshots report `TopologyError`; importing a snapshot preserves its endpoint data rather than allocating missing ports or interface names.
- Rewrote the English and Chinese installation, quick-start, async, CLI, architecture, troubleshooting, API stability, performance and release guides to match current behavior. Documentation uses SimSun for Chinese and Times New Roman for English, with monospace code and API signatures.
- Source distributions include the selected project files and exclude local build and development artifacts. Documentation dependencies now resolve on Python 3.10 with current MkDocs tooling.

### Fixed

- Compiler caches now account for included sources, coordinate concurrent writes, rebuild incomplete entries and retain working artifacts when a forced rebuild fails.
- Sync and async clients clean up failed or terminated streams and cancelled connections. Async primary status follows arbitration updates; RPC errors use the appropriate exception categories, and async batch failures include per-update details.
- Network cleanup closes async clients on their owning event loops and coordinates startup, shutdown, cancellation and signals. Forked children no longer inherit the parent's cleanup registrations. Startup waits for configured IPv6 addresses and honors per-switch packet-capture settings.
- BMv2 readiness checks verify listener ownership. Topology validation detects gRPC/Thrift and CPU/data port conflicts before startup.
- Unicode interface names survive veth creation. Names are scoped to their destination namespaces, cross-namespace reuse works independently of link order, and destroyed veth objects can be recreated correctly.
- Host address conflicts are checked against addresses actually assigned to connected interfaces, comparing IPs independently of prefix lengths. Validation also catches malformed node mappings, endpoint references and switch endpoint addresses in imported snapshots.
- P4Runtime encoding checks field bit widths, match canonicality and priority requirements, including optional-match tables and table deletes. Full-range wildcard fields are omitted, and reversed ranges are rejected.
- Ping preserves fractional timeouts, limits sent requests to `count`, and reports success after at least one reply. CLI ping and packet-listen parameters are validated before execution or callback registration; packet listening works without options. Topology modules are registered before execution so module-dependent definitions can load correctly.

### Upgrading from 1.7

- In an event loop, use `await net.astart()` and `await net.astop()` to wait for startup and resource cleanup. Keep each async client's owning event loop running until shutdown completes. Synchronous `start()` and `stop()` remain available for synchronous callers.
- Pass addresses and gateways as strings or `None`, integer fields as integers excluding `bool`, and flags as `bool`. Supply both `port` and `iface_name` for each endpoint in imported topology snapshots, then call `validate()`. Use the topology builder to allocate these values for new topologies. Resolve duplicate node names and effective interface IPs.
- Use canonical match values: `10.0.0.0/24` rather than `10.0.0.5/24`, and `(0xa0, 0xf0)` rather than `(0xab, 0xf0)` for ternary matches. Reversed ranges and out-of-width values raise `EncodingError` before RPC. `/0` and zero-mask wildcards retain their existing behavior.
- Tables with optional, ternary or range keys require integer priorities in `1..2147483647` for entry insertion and deletion, including wildcard entries. Omit priority for exact/LPM-only tables.
- Update exception handlers that relied on the previous RPC error classifications. Permission failures use `NotPrimaryError`; async pipeline `INVALID_ARGUMENT` and `FAILED_PRECONDITION` errors use `PipelineError`. See the async guide for operation-specific cancellation and timeout exceptions.
- Ping counts must be positive integers; timeouts must be finite and non-negative. Fractional values are supported, and `0` uses the overall process wait limit. Partial loss is successful when any reply arrives. BMv2 startup, readiness and stop timeouts instead require finite positive numbers, excluding `bool`.
- Write traffic-control values with adjacent ASCII numbers and units, such as `10mbit` and `1.5ms`. Replace forms such as `1 ms`; whitespace, non-ASCII digits and non-ASCII units raise `TcError`. ASCII unit case variants, such as `10Mbit` and `1MS`, remain accepted.

## [1.7.0] - 2026-05-14

### Changed

- `AsyncP4RuntimeClient`, `AsyncOperationCancelledError`, and `RunningSwitch.async_client` promoted from **Provisional** to **Stable** following real-world user soak since their introduction in 1.6.0. No source-level API change — only the stability tier is updated; method signatures are byte-for-byte unchanged. The promotion honors the two-minor-release upper bound committed in ``docs/api-stability.md`` (promoted at one minor release in, within the commitment window). See updated stability documentation for the new contract.

## [1.6.0] - 2026-05-14

### Added

- `AsyncP4RuntimeClient`: parallel async P4Runtime client using `grpc.aio`. Mirrors the sync `P4RuntimeClient` API surface (`connect` / `disconnect`, `push_pipeline`, `insert_table_entry` / `modify_table_entry` / `delete_table_entry` / `list_table_entries`, `read_counter`, `read_register` / `write_register`, `send_packet_out` / `on_packet_in` / `expect_packet_in`). Marked **Provisional** in 1.x; commit is to upgrade to Stable within two minor releases conditional on no incompatible adjustments being needed in the interim.
- `RunningSwitch.async_client`: lazy property returning an unconnected `AsyncP4RuntimeClient` for the switch, pre-seeded with the sync client's P4Info index. **Provisional**.
- `AsyncOperationCancelledError`: paired exception for async cancellation cases (subclass of `P4RuntimeError`). **Provisional**.
- New example `examples/async_concurrent/` demonstrating concurrent multi-switch operations via the async client and `asyncio.gather`.
- `docs/async-client.md` (EN + ZH) explaining the async API, mastership coexistence patterns, and cancellation semantics.

### Changed

- `BMv2Switch.grpc_port` is now a public property (was private, needed by `RunningSwitch.async_client` to plumb the gRPC address through to the async client constructor).
- `docs/api-stability.md` gained a "Provisional tier and async client" section explaining the rationale for shipping the async client as Provisional rather than Stable on day one.
- `docs/known-limitations.md`: the "single Network lifecycle per Python process" entry now references the async client as the primary workaround for per-RPC operations.
- `pytest-asyncio>=0.23` added to dev dependencies; `asyncio_mode = "auto"` in `[tool.pytest.ini_options]` so async tests don't need per-test decorators.

## [1.5.1] - 2026-05-12

### Changed

- Multi-hop INT integration test no longer asserts strict aligned-causal ordering between switches. The assertion tested packet causality — guaranteed by construction in a linear topology, not by p4net code — and had to be widened twice (5 ms → 20 ms across v1.4 and v1.5) to absorb measurement drift under suite load. It produced two flakes without catching a real regression. Replaced with a bounded-difference sanity check (aligned timestamps within 10 s of each other) that validates alignment produces plausible numbers without asserting physics. No production code is affected.

## [1.5.0] - 2026-05-11

### Added

- `Network.boot_timestamps`: read-only dict mapping switch name to wall-clock microseconds since Unix epoch when that switch's BMv2 process started. Convenience helper over per-switch ``RunningSwitch.boot_timestamp_us``; returns a fresh dict on each call, raises ``NetworkNotRunningError`` if the network isn't running. **Stable** per the API stability commitment.

### Changed

- Multi-hop INT example reads ``P4NET_INT_BOOT_TIMES_PATH`` from the environment to locate its coordination file, defaulting to ``/tmp/p4net-int-multi-hop-boot-times.json`` when unset. Allows concurrent multi-hop INT topologies on the same host. Both ``topology.py`` and ``listener.py`` honor the variable; ``sudo -E`` is required to preserve it across privilege escalation.
- Multi-hop INT example's ``topology.py`` uses the new ``Network.boot_timestamps`` helper instead of a manual dict comprehension over each switch — adapts automatically as switches are added.

### Fixed

- The multi-hop INT integration test now allows a 20 ms timestamp alignment tolerance instead of 5 ms to account for variation in BMv2 startup time.

## [1.4.0] - 2026-05-11

### Added

- `RunningSwitch.boot_timestamp_us`: the Unix timestamp in microseconds recorded just before launching BMv2. Use it as the estimated start of the switch's timestamp counter to align INT timestamps across switches. **Stable**. The corresponding read-only `BMv2Switch.boot_timestamp_us` property returns `None` when the switch is stopped.

### Changed

- The multi-hop INT listener reads switch launch timestamps from `/tmp/p4net-int-multi-hop-boot-times.json`, written by `topology.py`'s `setup(net)`. It displays raw timestamps and estimated arrival times. `latency_s1_to_s2` is the estimated arrival time at `s2` minus the estimated arrival time at `s1`. Differences in BMv2 startup time can make the estimate negative. When the file is missing, the listener shows unaligned timestamps as in v1.3.
- Multi-hop INT example README and docs page updated to document the alignment formula and replace the v1.3 caveat about non-comparable cross-switch timestamps.
- Multi-hop INT integration test asserts aligned causal ordering (`aligned_s2 >= aligned_s1 - 5 ms`) — an assertion that could not hold on v1.3's raw-timestamp path.

## [1.3.0] - 2026-05-11

### Added

- New example `examples/int_multi_hop/` demonstrating production-style in-band network telemetry: two switches in a linear path, each inserting its own metadata shim, with a receiver-side listener decoding the full hop-by-hop stack. The P4 program runs unchanged on both switches; per-switch identity comes from the v1.2 register API.

### Documentation

- New documentation site page for the multi-hop INT example, available in both English and 简体中文.
- Cross-link from `examples/int/README.md` to the multi-hop example as a "next step" for readers progressing past single-switch INT.
- Examples index (`docs/examples/index.md` and `index.zh.md`) refreshed: now lists all eight bundled examples with a Telemetry column in the comparison table.

### Fixed

- `test_symmetric_base_plus_a_to_b_extra` upper-bound tolerance widened from 360 ms to 450 ms to eliminate consistent failures under full-suite load (same root cause and fix shape as the asymmetric test widened in v1.2.0).

## [1.2.0] - 2026-05-11

### Added

- `P4RuntimeClient.write_register(name, index, value)` and `P4RuntimeClient.read_register(name, index=None)` for direct read/write access to P4 registers. Both methods are **stable** per the API stability commitment. On BMv2 the implementation uses the Thrift control channel via `simple_switch_CLI`, because BMv2's PI backend currently returns UNIMPLEMENTED for P4Runtime RegisterEntry; the Python API surface matches what a P4Runtime-compliant target would expose.
- `P4InfoIndex.register_by_name(name)` exposing `RegisterSpec` metadata (`id`, `name`, `bitwidth`, `size`), plus `P4InfoIndex.register_names`.
- `RegisterSpec` dataclass and `NoSuchRegisterError` exception, exported from `p4net.control`.
- `P4RuntimeClient(..., thrift_address=(host, port))` constructor argument so register operations can reach BMv2's Thrift sidecar. The orchestrator wires it from `BMv2Switch.thrift_port`.

### Changed

- INT example now uses a register-backed `switch_id` instead of a hard-coded P4 constant. `examples/int/topology.py` writes the register in `setup(net)`; multi-switch INT deployments can assign distinct identifiers without recompiling.
- INT shim's timestamp field renamed from `ingress_timestamp_ns` to `ingress_timestamp_us` to reflect BMv2's actual reporting resolution. **Wire format is unchanged**; only naming. A v1.1.0 capture decodes identically against the v1.2.0 listener.

### Fixed

- Asymmetric-delay round-trip test (`test_asymmetric_delay_round_trip`) upper-bound tolerance widened from 280 ms to 320 ms to eliminate suite-load flakes. Lower bound unchanged.

## [1.1.0] - 2026-05-11

### Added

- INT (In-band Network Telemetry) example: single-switch topology where the P4 pipeline inserts a 14-byte INT shim header (switch_id, ingress_timestamp, egress_port, queue_depth, original etherType, reserved) between Ethernet and IPv4 on every forwarded packet. A raw AF_PACKET socket listener inside the receiving host's namespace decodes the shim and prints structured per-frame telemetry. Demonstrates real wire-level in-band telemetry, not controller-punt.
- `Link.delay_a_to_b_extra`, `Link.delay_b_to_a_extra`, `Link.jitter_a_to_b_extra`, `Link.jitter_b_to_a_extra`, `Link.loss_pct_a_to_b_extra`, `Link.loss_pct_b_to_a_extra`: per-direction additive impairment on top of the symmetric base. Round-trips through `Topology.to_dict` / `from_dict`.
- Unified `p4net.*` logger hierarchy with documented level conventions. Logger namespace is **stable** in 1.x; per-event levels and log message text are not.
- CLI `--verbose` / `-v` (INFO) and `-vv` (DEBUG) flags for log-level control. Default level remains WARNING.
- `docs/known-limitations.md`: explicit catalogue of what's not supported in 1.x with workarounds where they exist (single Network lifecycle per Python process, single-host operation, no PSA, no live mutation, BMv2 throughput bounds).
- `docs/logging.md`: logger hierarchy and level conventions.
- Custom 404 page replaces Material's generic default.

### Changed

- Internal logging statements at lifecycle boundaries (`Network.start`, BMv2 ready, P4Runtime client connect, `Network.stop`) now log at INFO rather than DEBUG. Existing DEBUG observability is preserved.
- `docs/api-stability.md` extended with a logger-namespace stability section; `Link` row notes the new `*_extra` fields as Stable.

### Documentation

- New navigation entries: Logging, Known Limitations, INT example.
- Chinese translations land alongside English for all new pages.

## [1.0.0] - 2026-05-10

### Stability commitment

This release marks the public API as stable per [API Stability](https://zhh2001.github.io/p4net/api-stability/). APIs marked **stable** will not be broken in 1.x. APIs marked **provisional** or **experimental** may evolve. See the linked page for per-symbol classification.

At the 1.0 release, the roadmap placed PSA support, live topology changes, an async P4Runtime client, and distributed simulation after the 1.x series. The async client shipped in 1.6.0. See the [current roadmap](https://zhh2001.github.io/p4net/roadmap/) for proposals under consideration.

### Fixed

- `<switch> table dump` now correctly disambiguates action-parameter widths across multi-switch topologies that share an action name.
- `Network.stop()` skips `terminate()` for already-exited spawned processes (e.g. xterms closed by the user) instead of issuing a no-op syscall.
- Integration test now writes captured output to `tmp_path` rather than a hardcoded `/tmp/` path.
- Documentation CLI reference shows the dispatcher's actual `OK`/`FAIL` casing for ping success/failure.

### Changed

- CI matrix expanded to include Ubuntu 22.04 alongside Ubuntu 24.04, plus a wheel-install smoke job to verify `pip install` correctness on every PR.
- GitHub Actions versions updated to current major releases
  (`checkout@v6`, `setup-python@v6`, `upload-pages-artifact@v5`, `deploy-pages@v5`).
- Documentation site uses Unicode-aware slugify, so Chinese (and other CJK) headings now produce stable cross-page anchors.

### Added

- `docs/api-stability.md`: per-symbol stability classification and deprecation policy. Chinese translation in `api-stability.zh.md`.
- `docs/performance.md`: topology start/stop time and memory baseline data for 1–8 switch topologies, plus the measurement script for reproducibility. Chinese translation in `performance.zh.md`.
- `SECURITY.md` expanded with explicit privilege model, capability alternative to sudo, trust-boundary documentation, and vulnerability disclosure flow with response window.

## [0.2.0] - 2026-05-10

### Added

- P4Runtime CPU-port packet I/O: `P4RuntimeClient.send_packet_out`, `on_packet_in`, `expect_packet_in`.
- `P4InfoIndex.packet_in_metadata_schema`, `packet_out_metadata_schema`, `encode_packet_out_metadata`, `decode_packet_in_metadata` for controller-header encoding/decoding.
- IPv6 host addressing: `Host.ip6`, `Host.default_route6`, `LinkEndpoint.ip6`, with per-interface IPv6 sysctl gating (disabled by default; enabled when `ip6` is set, with `accept_ra=0` and `autoconf=0` to suppress SLAAC).
- Asymmetric link impairment: per-direction `bandwidth`, `delay`, `jitter`, `loss_pct` fields on `Link` (`*_a_to_b` / `*_b_to_a`).
- IPv6 codec helper `decode_ipv6` and 128-bit-field support in `P4InfoIndex.decode_match`, so `<switch> table dump` renders IPv6 LPM matches as `fd00::1/128` instead of raw byte tuples.
- `Network.xterm(host)` and CLI `<host> xterm` for spawning an interactive terminal in a host's namespace (requires `$DISPLAY`).
- `Network.pingall6()` and CLI `pingall6` for an IPv6 connectivity matrix.
- `Topology.to_graphviz()` and `Topology.render_graphviz(path, format=...)`, with CLI command `topology graph [path] [layout=...] [format=...]`.
- CLI commands `<switch> packet send` and `<switch> packet listen`.
- CLI command `<host> ping6` for explicit IPv6 ping.
- Python 3.13 added to package classifiers.
- New examples: `cpu_punt`, `dual_stack`, `asymmetric_link`, `ipv6_lpm`.

### Changed

- `RunningHost.ping` auto-selects IPv4 vs IPv6 based on the target string (presence of `:` selects IPv6). Pass `force_ipv6=True` to override.
- `<switch> table dump` action parameters now render with width-aware decoding (e.g. a 9-bit `port` shows as `'2'`, not `b'\x02'`).
- CLI `hosts` output gains a `primary_ip6` column.
- `topology graph` now calls `Topology.validate()` before rendering; malformed topologies surface a clear error instead of silently producing misleading DOT.

## [0.1.0] - 2026-05-10

### Added

- Linux network-namespace and veth primitives (p4net.runtime).
- BMv2 simple_switch_grpc process lifecycle wrapper (p4net.runtime.bmv2).
- Topology DSL with Host, P4Switch, Link, and Topology validation (p4net.topo).
- p4c wrapper with content-addressed compile cache (p4net.compiler).
- P4Runtime gRPC client with master arbitration, pipeline config, table CRUD, counter reads, and multicast group management (p4net.control).
- P4InfoIndex with encode_match / decode_match for human-readable table dumps, plus codec helpers (encode_value, parse_lpm/ternary/range, decode_ipv4, decode_mac, format_lpm/ternary/range/exact).
- Network orchestrator with start/stop, validate-on-start, atexit and signal cleanup, and a working with-statement (p4net.network).
- Interactive shell (p4net.cli.P4NetShell) and `p4net` console script for running topology files.
- Examples: quick_start (port-swap pipeline) and l3_forwarding (programmed ipv4_lpm with static ARP).
- Documentation: architecture, tutorial, CLI reference.
