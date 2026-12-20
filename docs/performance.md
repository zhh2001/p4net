---
description: Reproduce topology startup, shutdown, idle CPU and memory measurements with recorded environments and raw samples.
---

# Performance baseline

The benchmark measures topology startup and shutdown times, along with idle CPU and memory use. It uses `ping` to check connectivity before sampling. The results below are from P4Net 2.0.0. [Run the benchmark locally](#run-locally) to measure your checkout.

## Methodology

[`tools/benchmark.py`](https://github.com/zhh2001/p4net/blob/v2.0.0/tools/benchmark.py) builds 1, 2, 4 and 8 switches, each connected to two hosts. The switch/host groups are independent: increasing the switch count increases the number of processes and namespaces, not the number of forwarding hops. Each switch runs the bundled `examples/quick_start/quick_start.p4` port-swap pipeline. BMv2 uses its default `info` log level, with packet capture disabled and no link impairments.

Each topology size runs five trials in each of two compiler-cache states:

- **Empty**: a new artifact directory for the trial. The first switch compiles the program and the remaining switches reuse those artifacts.
- **Warm**: compile the program into a new trial directory before timing startup. All switches reuse the artifacts. P4 preprocessing still runs on each call.

These labels describe p4net's compiler artifact cache. The script does not clear the operating system's file cache. Cache hits are checked against the expected pattern and saved for each trial. Cache and topology-size order alternate between trials.

Every trial starts a fresh Python interpreter. The coordinator never opens a gRPC connection, so one trial's gRPC threads cannot affect the next trial's process creation. Garbage collection keeps its normal settings.

| Metric | Definition |
| --- | --- |
| Start (s) | Wall time immediately around `Network.start()`. Includes compilation/cache lookup, namespace and interface setup, sequential BMv2 startup, P4Runtime connection and pipeline installation. Excludes interpreter startup, topology construction and warm-cache preparation. |
| Stop (s) | Wall time immediately around `Network.stop()`, including control connection closure, BMv2 shutdown, interface and namespace removal. |
| Idle CPU (%) | Sum of user and system CPU time for the topology's Python worker and all its BMv2 processes, divided by the actual sampling interval. 100% means one logical CPU, so the sum can exceed 100%. |
| PSS (MiB) | Mean of sampled, summed proportional resident memory for those same processes. Shared mappings are divided among the processes that map them. |
| RSS sum (MiB) | Mean of sampled, summed resident memory for those same processes. Shared pages can be counted more than once. |
| Connectivity | One IPv4 ping in each direction within every host pair. Every check must pass for the trial to produce a result. |

Startup and shutdown use Python's
[`perf_counter_ns()`](https://docs.python.org/3/library/time.html#time.perf_counter_ns). After the connectivity checks, the topology settles for one second. The coordinator then samples the idle process group every 250 ms for five seconds. It reads CPU ticks from `/proc/PID/stat` and memory from `/proc/PID/smaps_rollup`, as described in the [Linux proc documentation](https://www.kernel.org/doc/html/latest/filesystems/proc.html). Process identities are checked throughout the window.

The resource figures cover the Python worker and BMv2 processes during that idle window. They exclude the coordinator, compiler subprocesses, kernel networking memory and other applications. Memory is an average of snapshots, not a peak for the full start/run/stop lifecycle. Pings run before sampling, without static ARP entries, and check connectivity without reporting RTT or throughput.

## Run locally

On Linux, run the script from a Git checkout or an unpacked source distribution. Install p4net in a virtual environment and make sure `p4c`, `simple_switch_grpc`, `ip` and `ping` are on `PATH`. Root is required for namespaces and process memory inspection.

From the source directory, first check the script and native dependencies:

```bash
sudo env "PATH=$PATH" .venv/bin/python tools/benchmark.py \
  --check --switches 1 2 --output .cache/benchmarks/check
```

`--check` runs one trial per size/cache combination, verifies cache behavior, both-direction connectivity, process-memory access and resource cleanup. It does not save performance samples, timings or a summary table.

For a baseline run, close CPU- or memory-intensive applications and wait for background activity to settle. If you restart the machine, let startup tasks finish before collecting data. Keep the power mode, WSL resource limits and other workload conditions consistent between runs.

```bash
sudo env "PATH=$PATH" .venv/bin/python tools/benchmark.py \
  --switches 1 2 4 8 --trials 5 \
  --idle-seconds 5 --interval 0.25 --settle 1 \
  --output .cache/benchmarks/baseline
```

The output directory must be new. Trial logs and results remain there if a later trial fails. The script requests teardown on errors or coordinator exit and checks for remaining topology processes, namespaces and switch interfaces after normal shutdown.

## Test rig

`environment.json` records the system timestamp, Git revision and working-tree status, script and P4 source hashes, Python and dependency versions, p4c/BMv2 versions, Linux/OS details, CPU information and affinity, memory information, load average and measurement settings. Keep this file with the results.

When run from an unpacked source distribution, `revision` and `working_tree` are `null`.

The report records the interpreter filename. P4 source paths are relative to the project directory. For sources outside it, the report keeps only the filename. `settings.output` is `.` relative to the report.

WSL2 results describe that WSL2 setup. Use measurements from the intended host when estimating another machine's startup time or memory needs.

This run used the P4Net 2.0.0 wheel from PyPI and the benchmark and P4 program from release commit [`cb53fca`](https://github.com/zhh2001/p4net/commit/cb53fca33b415026d8412c515c9d8b8ca7c0de09).

| Item | Recorded value |
| --- | --- |
| Collection window | 2026-12-20 19:48–19:54, UTC+08:00 |
| CPU | Intel Core i5-13500H, 16 logical CPUs available to the process |
| Memory | 7.75 GiB visible to WSL2 |
| System | Ubuntu 24.04.5 LTS, Linux 6.6.87.2-microsoft-standard-WSL2 |
| Python | 3.12.3 |
| Native tools | p4c 1.2.5.10 (`8b6de3c57`, Release), BMv2 `1.15.9` (Thrift enabled), PI 0.1.7 |
| Libraries | grpcio 1.86.1, pyroute2 0.9.8, protobuf 7.37.1, p4runtime 1.6.0 |

## Results

`results.json` contains all completed trials. Each trial directory also contains its own `result.json`, topology names, compiler artifacts and BMv2/worker logs. The result includes per-process resource snapshots and both-direction ping outcomes. A failed trial stops the run instead of contributing a partial result to the summary.

`summary.md` reports the median startup time, shutdown time, idle CPU percentage and mean sampled memory across the five trials for each size/cache combination. Keep the raw samples when publishing the table so variation can be inspected.

All 40 trials completed, all 300 directional ping checks succeeded and every trial passed its cleanup checks. Each trial recorded 21 samples over an idle window of 5.002–5.011 seconds.

| Switches | Hosts | Cache | Trials | Start (s) | Stop (s) | Idle CPU (%) | PSS (MiB) | RSS sum (MiB) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 2 | empty | 5 | 0.577 | 0.213 | 0.6 | 75.0 | 90.0 |
| 1 | 2 | warm | 5 | 0.342 | 0.205 | 0.4 | 75.0 | 90.0 |
| 2 | 4 | empty | 5 | 0.953 | 0.384 | 0.8 | 87.9 | 122.7 |
| 2 | 4 | warm | 5 | 0.729 | 0.392 | 0.8 | 87.9 | 122.9 |
| 4 | 8 | empty | 5 | 1.631 | 0.782 | 1.2 | 113.1 | 188.1 |
| 4 | 8 | warm | 5 | 1.445 | 0.785 | 1.6 | 113.1 | 188.2 |
| 8 | 16 | empty | 5 | 3.103 | 1.574 | 2.6 | 163.2 | 319.1 |
| 8 | 16 | warm | 5 | 2.870 | 1.548 | 2.2 | 163.2 | 319.4 |

Each cell shows the median across five trials. Memory figures use the mean sample value from each trial. One logical CPU counts as 100%. On this host a 10 ms CPU tick contributes about 0.2 percentage points over five seconds.

Startup ranged from 0.548–0.597 seconds for one switch with an empty cache. With eight switches and a warm cache, startup took 2.745–2.954 seconds and shutdown took 1.522–1.702 seconds.

[Download the 2.0.0 baseline](assets/benchmarks/2026-12-20-cb53fca-py312.zip) for the raw samples, environment, logs, script, P4 program and SHA-256 manifest. The [previous dataset](assets/benchmarks/2026-10-23-b2ebbc9-py312.zip) remains available at its original address.

## Observations

With a warm cache, median startup took 0.19–0.24 seconds less than with an empty cache at the same size. At eight switches and sixteen hosts, warm-cache median startup was 2.870 seconds and shutdown was 1.548 seconds. Median idle PSS was 163.2 MiB, and median CPU use was 2.2% of one logical CPU.

When stopping BMv2, P4Net waits up to five seconds after `SIGTERM` before sending `SIGKILL`.

## Caveats

The baseline sends only connectivity probes. It does not measure throughput, loss under load, RTT distributions or switch processing latency. The P4 program, table contents, BMv2 build, logging, packet capture and traffic pattern affect forwarding performance. See [Known limitations](known-limitations.md) and [BMv2's performance notes](https://github.com/p4lang/behavioral-model/blob/main/docs/performance.md) when designing a traffic benchmark.
