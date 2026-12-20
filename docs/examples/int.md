---
description: Insert and read a 14-byte INT header on IPv4 packets forwarded by one switch.
---

# INT (in-band network telemetry)

The switch inserts a 14-byte telemetry header, called a shim, into each forwarded IPv4 packet. The receiver reads the switch ID, ingress timestamp, egress port, queue depth, and original EtherType from this header.

## Run it

The example writes switch IDs through P4Runtime. Check the [BMv2 and PI versions](../getting-started/installation.md#register-access) before starting. The experiment runs without Thrift.

From the repository root, start the topology in the first terminal.

```sh
sudo p4net examples/int/topology.py
```

Once the `p4net>` prompt appears, open a second terminal in the repository root and start the listener in `h2`.

```sh
sudo ip netns exec h2 python3 examples/int/listener.py --iface h2-eth0 --count 3
```

When the listener prints `waiting for INT frames`, send three ICMP requests from a third terminal.

```sh
sudo ip netns exec h1 ping -c 3 -W 1 10.0.0.2
```

The switch adds an INT header to each request. The listener receives all three frames. The receiving host sends no ICMP replies, so `ping` reports `100% packet loss`.

The listener prints one line per frame.

```
[listener] bound on h2-eth0, waiting for INT frames
[switch=1 ts=745907us egress=2 queue=0 next_proto=0x0800] 10.0.0.1 -> 10.0.0.2
[switch=1 ts=1750021us egress=2 queue=0 next_proto=0x0800] 10.0.0.1 -> 10.0.0.2
[switch=1 ts=2754336us egress=2 queue=0 next_proto=0x0800] 10.0.0.1 -> 10.0.0.2
```

The listener exits after three frames. The value `switch=1` comes from the `MyIngress.switch_id` register.

If you are finished, enter `exit` at the `p4net>` prompt to stop the topology.

### Optional check with the BMv2 CLI

If BMv2 has Thrift enabled and `simple_switch_CLI` is installed, return to the first terminal and use [`s1 cli`](../cli.md#switch-cli) to read the register.

```text
p4net> s1 cli
RuntimeCmd: register_read MyIngress.switch_id 0
MyIngress.switch_id[0]= 1
```

Press `Ctrl-D` to return to P4Net, then enter `exit` to stop the topology.

## Topology

`examples/int/topology.py`:

```python
--8<-- "examples/int/topology.py"
```

The `setup(net)` hook installs the IPv4 forwarding entries via P4Runtime and configures static ARP on both hosts.

## Read and write registers in Python { #register-check }

When setting the switch ID in `setup(net)`, you can also read back the value. With an index, the synchronous client's `read_register()` returns an integer. Without an index, it returns the whole array in index order.

```python
client = net.switch("s1").client
client.write_register("MyIngress.switch_id", index=0, value=1)
assert client.read_register("MyIngress.switch_id", index=0) == 1
assert client.read_register("MyIngress.switch_id") == [1]
```

Both clients support `bit<W>` registers. Backups can read them. Only the primary can write. See the [async client guide](../async-client.md#async-registers) for the async calls.

## P4 program

`examples/int/int.p4`:

```p4
--8<-- "examples/int/int.p4"
```

- The deparser emits the shim between Ethernet and IPv4 when its valid bit is set. The outer EtherType is `0x88B6` and the shim’s `next_proto` carries the original EtherType (`0x0800` for IPv4).
- The ingress control adds the shim after the LPM table sets `std.egress_spec`. The egress control fills `queue_depth` with the number of packets still in the queue after dequeue.
- `setup(net)` writes switch ID 1 to the `MyIngress.switch_id` register. Changing this value in `setup(net)` leaves the P4 program intact.

## The listener

`examples/int/listener.py`:

```python
--8<-- "examples/int/listener.py"
```

The listener opens a raw `AF_PACKET` socket, filters by `etherType == 0x88B6`, decodes the 14-byte shim by byte offset, and prints structured output.

At the traffic rate used here, the egress queue is typically empty, so `queue_depth` is usually zero.

## Variations to try

If you stopped the topology, start it again. Before each trial, start the listener with `--count 3` and wait for `waiting for INT frames`.

For the first trial, send three requests one second apart.

```sh
sudo ip netns exec h1 ping -c 3 -i 1 -W 1 10.0.0.2
```

Restart the listener, then send three requests 0.2 seconds apart.

```sh
sudo ip netns exec h1 ping -c 3 -i 0.2 -W 1 10.0.0.2
```

For each trial, subtract each `ts` value from the next one. The result is the interval between arrivals at the switch in microseconds. Expect gaps close to 1,000,000 µs in the first trial and 200,000 µs in the second.

Follow the [two-switch INT example](int-multi-hop.md) to read a telemetry header from each hop.
