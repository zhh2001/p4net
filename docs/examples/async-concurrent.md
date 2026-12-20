---
description: A three-switch mesh with IPv4 forwarding entries installed concurrently using AsyncP4RuntimeClient and asyncio.gather.
---

# Async concurrent multi-switch

Three switches form a full mesh. The example uses `AsyncP4RuntimeClient` and `asyncio.gather()` to populate their IPv4 LPM tables concurrently.

## Run it

From the repository root, start the topology.

```sh
sudo p4net examples/async_concurrent/topology.py
```

`setup(net)` connects to the three switches, then times the nine concurrent table writes. Once the writes finish, the async clients close their connections. The entries stay on the switches for forwarding. With `-v`, each client logs `disconnected`.

Run `pingall` at the `p4net>` prompt.

```
p4net> pingall
Pinging 6 host pairs...
2/6 host pairs checked
4/6 host pairs checked
H \ H  h1   h2   h3
h1     -    1    1
h2     1    -    1
h3     1    1    -
6/6 succeeded
```

The matrix reports `6/6 succeeded`, covering both directions between each pair of hosts.

When finished, enter `exit` at the `p4net>` prompt to stop the topology.

To measure serial and concurrent writes for the same nine entries, follow the [timing exercise in the example README](https://github.com/zhh2001/p4net/blob/main/examples/async_concurrent/README.md#timing-the-inserts).

## Topology

`examples/async_concurrent/topology.py`:

```python
--8<-- "examples/async_concurrent/topology.py"
```

Each host is on its own IPv4 subnet. `setup(net)` adds a `/32` on-link route and a static neighbor entry for each of the other two hosts. The switches forward the frames across the mesh using their IPv4 destination addresses.

## P4 program

`examples/async_concurrent/concurrent.p4`:

```p4
--8<-- "examples/async_concurrent/concurrent.p4"
```

## See also

- The [async client guide](../async-client.md) covers election IDs, primary status and connection management.
- [API stability](../api-stability.md#p4netcontrol) lists the compatibility guarantees for the control plane.
