---
description: 异步 P4Runtime 客户端的连接、主控权、表项操作、寄存器读写、PacketIn 和错误处理。
---

# 异步客户端

`AsyncP4RuntimeClient` 使用 `grpc.aio`，适合并发配置多台交换机，或在事件循环中接收 PacketIn。它与同步客户端 `P4RuntimeClient` 使用相同的表项编码和异常体系，但调用方式、部分方法和返回值不同。该接口自 1.7.0 起属于 1.x 的[稳定 API](api-stability.md#p4netcontrol)。

## 完整示例

下面的程序启动一台交换机和两台主机，写入一条 IPv4 路由并读回表项。`await net.astart()` 在工作线程中完成编译和流水线下发，异步客户端直接使用同步客户端的 P4Info 索引。示例使用较大的选举 ID，让异步客户端获得主控权。

在仓库根目录将代码保存为 `async_demo.py`：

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

使用已安装 p4net 的 Python，以 root 身份运行：

```bash
sudo "$(command -v python)" async_demo.py
```

输出中应有 `MyIngress.ipv4_lpm` 表项，动作参数为 `{'port': b'\x02'}`。完整拓扑转发配置可参见[异步并发示例](examples/async-concurrent.md)。

## 连接与主控权

`net.switch("s1").async_client` 会延迟创建并缓存一个尚未连接的客户端。同一 `RunningSwitch` 的两个客户端共用 P4Info 缓存。异步客户端首次连接时从交换机回读当前 P4Info。手动构造的客户端首次连接时使用 `info_index=` 提供的索引。同步和异步客户端各有自己的通道与选举 ID，连接其中一个不会关闭另一个。

在同一事件循环中连接、使用和关闭异步客户端。[gRPC AsyncIO 文档](https://grpc.github.io/grpc/python/grpc_asyncio.html#caveats)也要求异步对象在创建它们的线程中使用。

如果交换机还没有安装流水线，主客户端建立连接后可以用 `push_pipeline()` 下发。

无论使用同步还是异步客户端，同一实例上的并发 `connect()` 都共用一次连接尝试。发起连接的调用为仲裁和 P4Info 回读设定总超时时间。使用异步客户端时，取消某个等待中的调用，连接尝试会继续。取消发起连接的调用时，客户端会清理连接，并向仍在等待的调用传播 `asyncio.CancelledError`。

StreamChannel 结束或报错后，客户端会清除连接和主控状态并关闭通道。可在同一实例上调用 `connect()` 重连。初次仲裁期间断流会直接结束连接等待，清理进行中调用 `connect()` 或 `disconnect()` 会等待清理完成。

同步和异步客户端断开后重连时，都会从交换机回读 P4Info，回读和仲裁共用连接超时时间。

未传入 `election_id` 时，异步客户端在首次连接时用当前毫秒时间戳生成选举 ID。`Network` 创建的同步客户端也使用时间戳，因此不要依赖创建顺序决定主控权。需要指定主控时，按完整示例自行构造客户端并传入选举 ID。选举 ID 按 `(high, low)` 比较。

若只需作为备用客户端读取，构造时设置 `election_id=(0, 0)`。该值允许客户端以备用身份完成连接。其他选举 ID 在初次仲裁未获得主控权时，`connect()` 会抛出 `NotPrimaryError` 并关闭连接。

`client.is_primary` 反映最近一次仲裁结果。连接后失去主控权仍可读表，P4Runtime 写请求会抛出 `NotPrimaryError`。`client.is_connected` 是布尔属性，使用时不加括号。

`grpc.aio` 仍使用后台线程。需要创建工作进程时，应先创建进程，再在各自进程中建立 gRPC 连接。

## 与同步接口的区别

| 操作 | 同步客户端 | 异步客户端 |
| --- | --- | --- |
| 连接与断开 | `connect()`、`disconnect()` | `await connect()`、`await disconnect()` |
| 表项写入 | 直接调用 | 同名方法，使用 `await` |
| 表项读取 | `list_table_entries()` 返回列表 | 返回异步迭代器，使用 `async for`，不先 `await` |
| P4Info 索引 | `client.index` | `client.info_index` |
| 流水线下发 | `set_pipeline_config()` 接收文件路径 | `await push_pipeline()` 接收 P4Info 文本和 BMv2 JSON 的字节内容 |
| 单个计数器单元 | `CounterData`，含包数和字节数 | `int`，仅返回包数 |
| 全部计数器单元 | `{索引: CounterData}` | `{索引: 包数}` |
| 寄存器访问 | `read_register()`、`write_register()` | 参数和返回类型相同，调用时使用 `await` |
| PacketIn 处理器 | 普通函数，在接收线程中调用 | 异步函数，在事件循环中等待执行 |
| `expect_packet_in()` | 阻塞等待调用后收到的第一条 PacketIn | 用 `await` 取出队列中最早的一条 PacketIn，队列为空时等待新报文 |

异步客户端目前没有 `get_pipeline_config()`、`clear_table()`、`reset_counter()` 或组播组操作。完整签名见[控制平面 API](api/control.md)。

异步表项迭代器使用调用 `list_table_entries()` 时的连接和 P4Info。迭代器在两条表项之间暂停时，可以下发流水线。如果连接或 P4Info 发生变化，需要重新查询。

自行下发流水线时，向 `push_pipeline()` 的第一个参数传入文本格式的 P4Info 字节。同步和异步客户端都可以用 `action="VERIFY"` 验证候选流水线，验证后保留当前 P4Info 索引。

用 `set_pipeline_config(action="COMMIT")` 或 `await push_pipeline(action="COMMIT")` 启用通过 `VERIFY_AND_SAVE` 保存的流水线。提交成功后，客户端会回读 P4Info。如果回读失败，客户端会报告错误并清除本地索引。

即使客户端等待超时，交换机也可能已经应用流水线变更。变更请求发出后，如果无法确认结果，客户端会清除缓存的 P4Info。重连可以恢复索引，同步客户端也可以直接调用 `get_pipeline_config()` 回读。`VERIFY` 或交换机明确拒绝变更时，客户端会保留当前索引。

## 2.0 开发版的寄存器访问 { #async-registers }

同步和异步客户端都通过 P4Runtime `RegisterEntry` 访问寄存器。从 1.x 升级时，请核对 [BMv2 和 PI 版本](getting-started/installation.md#register-access)及[构造参数的变化](api-stability.md#register-migration)。

在上面的完整示例中，将交换机的 `p4_src` 改为 `Path("examples/int/int.p4")`。[INT 流水线](examples/int.md)用单个寄存器单元保存交换机 ID。在 `async with client:` 代码块内、写入表项之前加入以下代码。

```python
name = "MyIngress.switch_id"
await client.write_register(name, index=0, value=7)
assert await client.read_register(name, index=0) == 7
assert await client.read_register(name) == [7]
```

示例中的异步客户端通过较大的选举 ID 获得主控权。使用 `election_id=(0, 0)` 连接的备用控制器可以读取同一寄存器，写入时会抛出 `NotPrimaryError`。

读取单个单元返回无符号整数，读取整个数组返回按索引排列的列表。交换机分批返回数据时，客户端会合并各批结果。读取超时覆盖整个 Read RPC。写入超时还包括等待流水线变更的时间。

## 表的默认动作

报文查表未命中时，交换机执行该表的默认动作。同步和异步客户端都可以用 `get_default_action()` 从交换机读取当前动作。方法返回 `(action_name, params)`，其中 `params` 的键是参数名，值是 P4Runtime 字节串。

下面的代码把未命中的 IPv4 报文转发到端口 2，读回动作，再恢复 P4 程序定义的初始默认动作。

```python
table = "MyIngress.ipv4_lpm"
await client.set_default_action(table, "MyIngress.set_egress_port", {"port": 2})
action, params = await client.get_default_action(table)
await client.reset_default_action(table)
```

同步客户端直接调用同名方法。表名和动作名取自 P4Info，参数格式与 `insert_table_entry()` 一致。设置和恢复适用于直接匹配表的可变默认动作。用 `const default_action` 定义的动作可以读取，设置或恢复时会抛出 `P4RuntimeError`。

## 并发操作与 PacketIn

对已连接且拥有主控权的多个客户端，可并发下发表项：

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

这样可以让多个交换机的 RPC 同时等待响应，实际耗时取决于请求量和交换机处理速度。

同步和异步客户端下发流水线前都会等待本客户端正在执行的表项和计数器操作。2.0 开发版中，两个客户端还会等待各自的寄存器操作完成。排队的操作在发送前会检查 P4Info 是否仍然有效。

同一 `RunningSwitch` 的两个客户端并发操作时，如果一路的流水线变更与另一路正在执行的操作冲突，后到的操作会抛出 `P4RuntimeError`。等待正在执行的操作结束后即可重试。

`on_packet_in()` 和它返回的注销函数都需要 `await`。下面的示例等待新注册的处理器收到第一条 PacketIn，超时时间为 5 秒。等待结束时注销处理器。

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

P4 程序需要将数据包送到 CPU 端口，具体配置见 [CPU punt 示例](examples/cpu-punt.md)。处理器由消息接收任务依次等待执行，耗时工作可交给队列或其他任务。

异步客户端为每条连接缓存最多 256 条 PacketIn，供 `expect_packet_in()` 读取。队列满时，新收到的报文只交给已注册的处理器，已入队的报文按原顺序保留。

同步和异步客户端的 `expect_packet_in()` 都会在连接关闭时结束等待并抛出 `ConnectionError`。

## 错误、超时与取消

RPC 错误会转换成 p4net 异常，原始 `grpc.aio.AioRpcError` 保留在 `__cause__` 中：

| RPC 状态 | 异常 |
| --- | --- |
| `PERMISSION_DENIED` | `NotPrimaryError` |
| `UNAVAILABLE` | `ConnectionError` |
| `ALREADY_EXISTS` | `DuplicateEntryError` |
| `NOT_FOUND` | `EntryNotFoundError` |
| `CANCELLED` | `AsyncOperationCancelledError` |
| 其他错误状态 | `P4RuntimeError` |

`push_pipeline()` 另将 `INVALID_ARGUMENT` 和 `FAILED_PRECONDITION` 转为 `PipelineError`。表项、计数器或寄存器请求的 `FAILED_PRECONDITION` 则是普通 `P4RuntimeError`，例如交换机尚未配置流水线时。

外层状态为 `UNKNOWN` 且携带逐条 P4Runtime 错误时，客户端使用第一个可识别的非成功状态码选择异常。无法解析出这样的状态码时，保留为 `P4RuntimeError`。

读写表项或寄存器、读取计数器或下发流水线时，如果连接在等待响应期间断开，操作会抛出 `ConnectionError`。

取消和超时的结果取决于具体操作。下表的超时指方法自身的 `timeout=` 参数：

| 操作 | 调用任务被取消 | 超时 |
| --- | --- | --- |
| `connect()` | `asyncio.CancelledError`。取消发起连接的调用时也会清理共享的连接尝试。 | 仲裁或 P4Info 回读超时后，共用该次连接尝试的调用均收到 `ConnectionError` |
| `push_pipeline()`、表项写入 | `AsyncOperationCancelledError` | `asyncio.TimeoutError` |
| `list_table_entries()` 的迭代 | `asyncio.CancelledError` | `P4RuntimeError`，原始 RPC 状态为 `DEADLINE_EXCEEDED` |
| `get_default_action()`、`read_counter()` | `AsyncOperationCancelledError` | `P4RuntimeError`，原始 RPC 状态为 `DEADLINE_EXCEEDED` |
| 寄存器操作、`expect_packet_in()` | `AsyncOperationCancelledError` | `P4RuntimeError` |

外层 `asyncio.wait_for()` 会取消正在等待的操作，其最终异常也受该操作的取消处理影响。

## 网络启停

[完整示例](#完整示例)用 `await net.astart()` 启动网络，并在 `finally` 块中调用 `await net.astop()` 完成关闭。

### 启动网络

在协程中使用 `await net.astart()` 启动网络。它先在调用线程安装清理处理器、注册网络，再由工作线程执行启动。需要自动处理 SIGINT/SIGTERM 时，让事件循环运行在主线程。Python 只允许在[主线程注册信号处理器](https://docs.python.org/3/library/signal.html#signals-and-threads)。同步接口 `net.start()` 仍可使用。

取消 `astart()` 后，它会等待启动线程结束。如果启动成功，它会先尝试关闭网络，再抛出 `CancelledError`。如果关闭失败，关闭异常会保留在 `CancelledError` 的异常链中。如果启动失败且没有其他关闭请求，`astart()` 会在尝试回收资源后抛出原始启动异常，即使已收到取消请求。

在启动期间调用 `stop()` 或 `astop()`，关闭过程会等启动线程结束后再释放资源。如果关闭打断了启动，且启动调用没有被取消，`astart()` 会抛出 `NetworkError`。

### 关闭网络

`await net.astop()` 会关闭网络缓存的异步客户端，再释放网络资源。自行构造的客户端需要用 `async with` 或 `await client.disconnect()` 关闭，完整示例使用了前一种方式。保持客户端所属的事件循环运行，直到关闭完成。取消 `astop()` 后，它会等待本次清理结束，再传播 `CancelledError`。如果清理失败，清理错误会保留在异常链中。

`net.stop()` 在事件循环之外会等待清理完成，在事件循环内则启动后台清理并返回。需要等待关闭时，使用 `await net.astop()`。

事件循环运行时，SIGINT/SIGTERM 处理器会先等待网络清理，再恢复原处理器并重新投递信号。事件循环之外使用同步清理。

### 关闭失败与重试

如果缓存的异步客户端所属的事件循环暂停，或等待客户端关闭时超时，其他网络资源仍会释放，等待清理的调用会抛出 `NetworkError`。让客户端所属的事件循环运行，再调用 `net.stop()` 或 `await net.astop()` 完成关闭。在这些客户端全部关闭前，用 `net.start()` 或 `await net.astart()` 重启同一个网络也会抛出 `NetworkError`。

如果异步客户端尚未断开，所属的事件循环就已关闭，网络仍会释放其他资源，并抛出 `NetworkError`，指出受影响的交换机。

gRPC 通道关闭失败时，`disconnect()` 会报告 `p4net.control.ConnectionError`。异步 `disconnect()` 在关闭通道期间被取消时，会等本次关闭结束再传播 `CancelledError`，并将关闭错误保留在异常链中。关闭网络时，其他资源仍会释放，通道错误会通过 `NetworkError` 报告。再次调用断开连接或关闭网络的方法，可以重试关闭原通道。异步客户端需要保持所属的事件循环运行。
