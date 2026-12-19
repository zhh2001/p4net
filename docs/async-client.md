---
description: Connecting the async P4Runtime client, managing primary status, programming tables, accessing registers, receiving PacketIn, and handling errors.
---

# Async client

`AsyncP4RuntimeClient` uses `grpc.aio` for concurrent switch programming and PacketIn handling in an event loop. It shares table encodings and the exception hierarchy with `P4RuntimeClient`, but some methods, call patterns, and return types differ. It has been a [stable API](api-stability.md#p4netcontrol) in p4net 1.x since 1.7.0.

## Complete example

This program starts one switch and two hosts, inserts an IPv4 route, and reads it back. `await net.astart()` compiles and installs the pipeline in a worker thread. The async client uses the sync client's P4Info index and a higher election ID to become primary.

Save the code as `async_demo.py` in the repository root:

```python
import asyncio
from pathlib import Path

from p4net import Network
from p4net.control import AsyncP4RuntimeClient
from p4net.topo import Topology

topology = Topology()
h1 = topology.add_host("h1", ip="10.0.1.1/24")
h2 = topology.add_host("h2", ip="10.0.2.1/24")
s1 = topology.add_switch("s1", p4_src=Path("examples/async_concurrent/concurrent.p4"))
topology.add_link(h1, s1, port_b=1)
topology.add_link(h2, s1, port_b=2)


async def main() -> None:
    net = Network(topology)
    await net.astart()
    try:
        sw = net.switch("s1")
        client = AsyncP4RuntimeClient(
            grpc_address=("127.0.0.1", sw.bmv2.grpc_port),
            device_id=sw.client.device_id,
            info_index=sw.client.index,
            election_id=(sw.client.election_id[0] + 1, 0),
        )
        async with client:
            await client.insert_table_entry(
                "MyIngress.ipv4_lpm",
                {"hdr.ipv4.dstAddr": "10.0.2.0/24"},
                "MyIngress.set_egress_port",
                {"port": 2},
            )
            async for entry in client.list_table_entries("MyIngress.ipv4_lpm"):
                print(entry)
    finally:
        await net.astop()


asyncio.run(main())
```

Run as root using the Python interpreter where p4net is installed:

```bash
sudo "$(command -v python)" async_demo.py
```

The output should contain a `MyIngress.ipv4_lpm` entry with action parameters `{'port': b'\x02'}`. See the [async concurrent example](examples/async-concurrent.md) for a full forwarding topology.

## Connections and primary status

`net.switch("s1").async_client` lazily creates and caches an unconnected client. The two clients on a `RunningSwitch` share a P4Info cache. The async client reads the current P4Info from the switch on its first connection. A client you construct yourself uses the `info_index=` argument on its first connection. Sync and async clients have separate channels and election IDs. Connecting one does not close the other.

Connect, use, and close an async client on the same event loop. The [gRPC AsyncIO documentation](https://grpc.github.io/grpc/python/grpc_asyncio.html#caveats) also requires async objects to be used on the thread where they were created.

After connecting to a switch with no installed pipeline, the primary client can install one with `push_pipeline()`.

Concurrent `connect()` calls on a single instance share one connection attempt in both clients. The first call sets the timeout for arbitration and any P4Info readback. With the async client, cancelling a waiting call leaves the attempt running. Cancelling the first call cleans up the attempt and propagates `asyncio.CancelledError` to the remaining callers.

When the StreamChannel ends or fails, the client clears its connection and primary status and closes the channel. Call `connect()` on the same instance to reconnect. If the stream ends during initial arbitration, the connection wait ends immediately. `connect()` and `disconnect()` wait for any cleanup already in progress.

Both clients read the switch's P4Info when they reconnect. The readback and arbitration share the connection timeout.

Without an explicit `election_id`, the async client generates one from the current millisecond timestamp at its first connection. The sync client created by `Network` also uses a timestamp, so do not rely on construction order to assign primary status. Construct a client with an explicit election ID, as in the complete example, when you need to choose which client writes. Election IDs are compared as `(high, low)` pairs.

For a backup client that only reads, construct it with `election_id=(0, 0)`. This value permits a backup connection. With other election IDs, an unsuccessful initial arbitration makes `connect()` raise `NotPrimaryError` and close the connection.

`client.is_primary` reflects the latest arbitration response. After losing primary status, a connected client can still read tables, while P4Runtime writes raise `NotPrimaryError`. `client.is_connected` is a Boolean property, used without parentheses.

`grpc.aio` still uses background threads. When creating worker processes, start the processes before opening gRPC connections in each process. See [gRPC's fork documentation](https://github.com/grpc/grpc/blob/master/doc/fork_support.md).

## Differences from the sync API

| Operation | Sync client | Async client |
| --- | --- | --- |
| Connect and disconnect | `connect()`, `disconnect()` | `await connect()`, `await disconnect()` |
| Table writes | Direct calls | Same method names, used with `await` |
| Table reads | `list_table_entries()` returns a list | Returns an async iterator, consumed with `async for` without a preceding `await` |
| P4Info index | `client.index` | `client.info_index` |
| Pipeline installation | `set_pipeline_config()` accepts file paths | `await push_pipeline()` accepts P4Info text and BMv2 JSON as bytes |
| One counter cell | `CounterData`, with packet and byte counts | `int`, containing only the packet count |
| All counter cells | `{index: CounterData}` | `{index: packet_count}` |
| Register access | `read_register()`, `write_register()` | Same arguments and return types, used with `await` |
| PacketIn handlers | Regular functions, called on the receiver thread | Async functions, awaited on the event loop |
| `expect_packet_in()` | Blocks for the first PacketIn received after the call | `await` returns the oldest queued PacketIn, or waits if the queue is empty |

The async client currently has no `get_pipeline_config()`, `clear_table()`, `reset_counter()`, or multicast group operations. See the [control-plane API](api/control.md) for full signatures.

A table iterator uses the connection and P4Info from the call to `list_table_entries()`. A pipeline push can proceed while the iterator is paused between entries. If the connection or P4Info changes, start a new query.

When installing a pipeline yourself, pass text-format P4Info bytes to `push_pipeline()`. On both clients, `action="VERIFY"` checks the candidate pipeline and keeps the current P4Info index.

Use `set_pipeline_config(action="COMMIT")` or `await push_pipeline(action="COMMIT")` to activate a pipeline saved with `VERIFY_AND_SAVE`. Both clients read back P4Info after the commit succeeds. If the read fails, the call reports the refresh error and clears the local index.

The switch can apply a pipeline change even if the client times out. Both clients clear their cached P4Info when they cannot confirm the result of a dispatched change. Reconnect to restore the index, or use `get_pipeline_config()` on the sync client. `VERIFY` and explicit rejections of a change keep the current index.

## Register access in the 2.0 development checkout { #async-registers }

Both clients use P4Runtime `RegisterEntry`. Check the [BMv2 and PI versions](getting-started/installation.md#register-access) and [constructor changes](api-stability.md#register-migration) when upgrading from 1.x.

To try a register with the complete example above, change the switch's `p4_src` to `Path("examples/int/int.p4")`. This [INT pipeline](examples/int.md) has a one-cell register. Add the following lines inside `async with client:` before the table write.

```python
name = "MyIngress.switch_id"
await client.write_register(name, index=0, value=7)
assert await client.read_register(name, index=0) == 7
assert await client.read_register(name) == [7]
```

The example's higher election ID makes the async client primary. A backup with `election_id=(0, 0)` can read the same cells. Its writes raise `NotPrimaryError`.

A read returns one unsigned integer or a list in index order, even when the switch splits the reply across messages. The read timeout covers the entire Read RPC. The write timeout also includes time waiting for a pipeline change.

## Table default actions

The default action runs when a packet misses every entry in a table. Both clients can read the action from the switch with `get_default_action()`. It returns `(action_name, params)`, where `params` maps parameter names to P4Runtime bytes.

For example, the following calls send IPv4 misses to port 2, read back the action, and restore the initial default from the P4 program.

```python
table = "MyIngress.ipv4_lpm"
await client.set_default_action(table, "MyIngress.set_egress_port", {"port": 2})
action, params = await client.get_default_action(table)
await client.reset_default_action(table)
```

Call the same methods directly on the sync client. Use table and action names from P4Info and pass parameters in the same format as `insert_table_entry()`. Set and reset apply to mutable defaults on direct match tables. A constant default action can be read. Setting or resetting it raises `P4RuntimeError`.

## Concurrent operations and PacketIn

For multiple connected primary clients, table writes can run concurrently:

```python
async def program_switches(clients: list[AsyncP4RuntimeClient]) -> None:
    await asyncio.gather(
        *(
            client.insert_table_entry(
                "MyIngress.ipv4_lpm",
                {"hdr.ipv4.dstAddr": "10.0.2.0/24"},
                "MyIngress.set_egress_port",
                {"port": 2},
            )
            for client in clients
        )
    )
```

This overlaps the time spent waiting for RPC responses across switches. Total time depends on the number of requests and the switches' processing speed.

On either client, a pipeline push waits for active table and counter operations on that client. In the 2.0 development checkout, both clients also wait for their own register operations. Queued operations check that their P4Info is still current before sending.

If a pipeline change overlaps an operation on the other `RunningSwitch` connection, the later operation raises `P4RuntimeError`. Retry after the in-progress operation finishes.

Both `on_packet_in()` and the unsubscribe function it returns require `await`. This example waits up to five seconds for the first PacketIn delivered to the new handler and unsubscribes when the wait ends.

```python
async def watch_packet(client: AsyncP4RuntimeClient) -> None:
    loop = asyncio.get_running_loop()
    first_packet: asyncio.Future[tuple[bytes, dict[str, int]]] = loop.create_future()

    async def handle_packet(payload: bytes, metadata: dict[str, int]) -> None:
        if not first_packet.done():
            first_packet.set_result((payload, metadata))

    unsubscribe = await client.on_packet_in(handle_packet)
    try:
        payload, metadata = await asyncio.wait_for(first_packet, timeout=5.0)
        print("PacketIn:", len(payload), metadata)
    finally:
        await unsubscribe()
```

The P4 program must send packets to the CPU port; see the [CPU punt example](examples/cpu-punt.md). The receiver task awaits handlers in sequence. Send lengthy work to a queue or another task.

The async client buffers up to 256 PacketIn messages per connection for `expect_packet_in()`. When the queue is full, new arrivals only go to registered handlers. The queue keeps the packets already waiting in arrival order.

On both clients, `expect_packet_in()` raises `ConnectionError` if the connection closes while the call is waiting for a packet.

## Errors, timeouts, and cancellation

RPC failures are translated into p4net exceptions, with the original `grpc.aio.AioRpcError` available through `__cause__`:

| RPC status | Exception |
| --- | --- |
| `PERMISSION_DENIED` | `NotPrimaryError` |
| `UNAVAILABLE` | `ConnectionError` |
| `ALREADY_EXISTS` | `DuplicateEntryError` |
| `NOT_FOUND` | `EntryNotFoundError` |
| `CANCELLED` | `AsyncOperationCancelledError` |
| Other error statuses | `P4RuntimeError` |

For `push_pipeline()`, `INVALID_ARGUMENT` and `FAILED_PRECONDITION` instead raise `PipelineError`. For table, counter, and register requests, `FAILED_PRECONDITION` is a regular `P4RuntimeError`, for example when no forwarding pipeline is configured.

When an outer `UNKNOWN` response contains per-update P4Runtime errors, the client selects the first recognized non-success code. If no such code can be decoded, it raises `P4RuntimeError`.

Table and register operations, counter reads, and pipeline pushes raise `ConnectionError` if the connection closes while they are waiting for a response.

Cancellation and timeout results depend on the operation. The timeout column refers to the method's own `timeout=` parameter:

| Operation | Calling task cancelled | Timeout |
| --- | --- | --- |
| `connect()` | `asyncio.CancelledError`. Cancelling the first call also cleans up the shared attempt. | An arbitration or P4Info readback timeout raises `ConnectionError` for the shared attempt |
| `push_pipeline()`, table writes | `AsyncOperationCancelledError` | `asyncio.TimeoutError` |
| Iterating `list_table_entries()` | `asyncio.CancelledError` | `P4RuntimeError`, caused by RPC status `DEADLINE_EXCEEDED` |
| `get_default_action()`, `read_counter()` | `AsyncOperationCancelledError` | `P4RuntimeError`, caused by RPC status `DEADLINE_EXCEEDED` |
| Register operations, `expect_packet_in()` | `AsyncOperationCancelledError` | `P4RuntimeError` |

An outer `asyncio.wait_for()` cancels the operation it is awaiting, so its final exception also depends on that operation's cancellation handling.

## Network startup and shutdown

The [complete example](#complete-example) uses `await net.astart()` to start the network and calls `await net.astop()` in a `finally` block.

### Starting a network

Use `await net.astart()` to start a network inside a coroutine. It installs cleanup handlers on the calling thread, registers the network, and runs startup in a worker thread. Run the event loop on the main thread for automatic SIGINT/SIGTERM cleanup. Python only allows [signal handler registration on the main thread](https://docs.python.org/3/library/signal.html#signals-and-threads). The synchronous `net.start()` remains available.

When `astart()` is cancelled, it waits for the startup worker to finish. If startup succeeds, `astart()` attempts to shut down the network before raising `CancelledError`. A shutdown failure becomes the cause of `CancelledError`. If startup fails and there is no separate shutdown request, `astart()` attempts to release the resources created during startup and raises the original startup error, even if the call was cancelled.

Shutdown requested through `stop()` or `astop()` waits for the startup worker before releasing resources. If shutdown interrupts startup and the startup call has not been cancelled, `astart()` raises `NetworkError`.

### Shutting down a network

`await net.astop()` closes the network's cached async clients before releasing network resources. Close clients you construct yourself with `async with` or `await client.disconnect()`, as the complete example does. Keep the clients' event loops running until shutdown finishes. If `astop()` is cancelled, it waits for the cleanup attempt before propagating `CancelledError`. If cleanup fails, `CancelledError` carries the cleanup error as its cause.

Outside an event loop, `net.stop()` waits for cleanup. Inside an event loop, it starts cleanup in a background thread and returns. Use `await net.astop()` when you need to wait for shutdown.

With a running event loop, the SIGINT/SIGTERM handler awaits network cleanup before restoring the previous handler and delivering the signal again. Outside an event loop, it uses synchronous cleanup.

### Shutdown errors and retries

If a cached async client's event loop is paused or the client takes too long to close, the remaining network resources are released and the waiting call raises `NetworkError`. Run the client's event loop and call `net.stop()` or `await net.astop()` again to finish shutdown. Until those clients finish closing, `net.start()` and `await net.astart()` raise `NetworkError`.

If an async client's event loop has already closed with the client still connected, shutdown releases the other network resources and raises `NetworkError` naming the affected switch.

If closing a gRPC channel fails, `disconnect()` reports `p4net.control.ConnectionError`. If an async `disconnect()` is cancelled during channel closure, it waits for the close attempt and propagates `CancelledError` with any close error as its cause. Network shutdown releases the other network resources and reports channel failures through `NetworkError`. Call the disconnect or shutdown method again to retry the original channel. Keep the owning event loop running for an async client.
