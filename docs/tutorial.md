---
description: A four-host, two-switch p4net walk-through covering IPv4 and IPv6 LPM forwarding, asymmetric link impairment, and CPU-port packet I/O.
---

# Tutorial

This tutorial expands the [Quick Start](getting-started/quickstart.md) topology to four hosts and two switches. Configure IPv4 and IPv6 forwarding and one-way link delays, then use PacketIn to inspect packets whose destinations have no matching route.

Set up the external tools and the CLI using the [installation guide](getting-started/installation.md).

## What we're building

```text
h1 --- 1 +----+             +----+ 1 --- h3
         | s1 | 3 ------- 3 | s2 |
h2 --- 2 +----+             +----+ 2 --- h4
```

The numbers are switch ports. Ports 1 and 2 on `s1` connect to `h1` and `h2`. Ports 1 and 2 on `s2` connect to `h3` and `h4`. Port 3 on each switch connects to the other switch.

- The four hosts use IPv4 addresses `10.0.0.1` through `10.0.0.4` (`/24`) and IPv6 addresses `fd00::1` through `fd00::4` (`/64`).
- Traffic from `h1` to `s1` incurs 50 ms of extra delay. Traffic from `s1` to `s2` incurs another 100 ms. Neither link adds delay in the reverse direction.
- Each switch uses `ipv4_lpm` for IPv4 and `ipv6_lpm` for IPv6. At startup, `setup(net)` installs entries in both tables through P4Runtime.

Create `tutorial.py` and `tutorial.p4` in the same directory. Put the Python blocks from steps 1, 2 and 4 in `tutorial.py` in that order. Save the P4 program from step 3 in `tutorial.p4`.

## Step 1: scaffold the topology

Save as `tutorial.py`:

```python
"""p4net tutorial: dual-stack forwarding with asymmetric impairment."""
from pathlib import Path

from p4net import Network
from p4net.topo import Topology

HERE = Path(__file__).resolve().parent
P4_SRC = HERE / "tutorial.p4"

topology = Topology()

h1 = topology.add_host("h1", ip="10.0.0.1/24", ip6="fd00::1/64",
                       mac="00:00:00:00:00:01")
h2 = topology.add_host("h2", ip="10.0.0.2/24", ip6="fd00::2/64",
                       mac="00:00:00:00:00:02")
h3 = topology.add_host("h3", ip="10.0.0.3/24", ip6="fd00::3/64",
                       mac="00:00:00:00:00:03")
h4 = topology.add_host("h4", ip="10.0.0.4/24", ip6="fd00::4/64",
                       mac="00:00:00:00:00:04")

s1 = topology.add_switch("s1", p4_src=P4_SRC, cpu_port=510)
s2 = topology.add_switch("s2", p4_src=P4_SRC, cpu_port=510)
```

Both switches load `tutorial.p4` and share the compiled files. This example sets the BMv2 CPU port to 510, matching the `CPU_PORT` constant in the P4 program below.

## Step 2: links with asymmetric delay

Append this block to `tutorial.py`.

```python
# Hosts on s1.
topology.add_link(h1, s1, port_b=1, delay_a_to_b="50ms")
topology.add_link(h2, s1, port_b=2)
# Hosts on s2.
topology.add_link(h3, s2, port_b=1)
topology.add_link(h4, s2, port_b=2)
# Backbone.
topology.add_link(s1, s2, port_a=3, port_b=3, delay_a_to_b="100ms")
```

`delay_a_to_b` adds delay to packets leaving the first endpoint passed to `add_link()`. Here it adds 50 ms from `h1` to `s1` and 100 ms from `s1` to `s2`. The reverse directions have no configured delay.

## Step 3: the P4 program

Save as `tutorial.p4`:

```p4
#include <core.p4>
#include <v1model.p4>

const bit<9> CPU_PORT = 510;

@controller_header("packet_in")
header packet_in_t { bit<9> ingress_port; bit<7> _pad0; }

@controller_header("packet_out")
header packet_out_t { bit<9> egress_port; bit<7> _pad0; }

header ethernet_t { bit<48> dstAddr; bit<48> srcAddr; bit<16> etherType; }
header ipv4_t {
    bit<4> version; bit<4> ihl; bit<8> diffserv; bit<16> totalLen;
    bit<16> identification; bit<3> flags; bit<13> fragOffset;
    bit<8> ttl; bit<8> protocol; bit<16> hdrChecksum;
    bit<32> srcAddr; bit<32> dstAddr;
}
header ipv6_t {
    bit<4> version; bit<8> trafficClass; bit<20> flowLabel;
    bit<16> payloadLen; bit<8> nextHdr; bit<8> hopLimit;
    bit<128> srcAddr; bit<128> dstAddr;
}

struct headers {
    packet_in_t  packet_in;
    packet_out_t packet_out;
    ethernet_t   ethernet;
    ipv4_t       ipv4;
    ipv6_t       ipv6;
}
struct metadata {}

parser MyParser(packet_in pkt, out headers hdr, inout metadata meta,
                inout standard_metadata_t std) {
    state start {
        transition select(std.ingress_port) {
            CPU_PORT: parse_packet_out;
            default:  parse_ethernet;
        }
    }
    state parse_packet_out { pkt.extract(hdr.packet_out); transition parse_ethernet; }
    state parse_ethernet {
        pkt.extract(hdr.ethernet);
        transition select(hdr.ethernet.etherType) {
            0x0800: parse_ipv4;
            0x86DD: parse_ipv6;
            default: accept;
        }
    }
    state parse_ipv4 { pkt.extract(hdr.ipv4); transition accept; }
    state parse_ipv6 { pkt.extract(hdr.ipv6); transition accept; }
}

control MyVerifyChecksum(inout headers hdr, inout metadata meta) { apply {} }

control MyIngress(inout headers hdr, inout metadata meta,
                  inout standard_metadata_t std) {
    action drop() { mark_to_drop(std); }
    action set_egress_port(bit<9> port) { std.egress_spec = port; }
    action punt() {
        std.egress_spec = CPU_PORT;
        hdr.packet_in.setValid();
        hdr.packet_in.ingress_port = std.ingress_port;
        hdr.packet_in._pad0 = 0;
    }
    table ipv4_lpm {
        key = { hdr.ipv4.dstAddr: lpm; }
        actions = { drop; set_egress_port; punt; }
        default_action = punt();
        size = 1024;
    }
    table ipv6_lpm {
        key = { hdr.ipv6.dstAddr: lpm; }
        actions = { drop; set_egress_port; punt; }
        default_action = punt();
        size = 1024;
    }
    apply {
        if (std.ingress_port == CPU_PORT) {
            std.egress_spec = hdr.packet_out.egress_port;
            hdr.packet_out.setInvalid();
        } else if (hdr.ipv4.isValid()) {
            ipv4_lpm.apply();
        } else if (hdr.ipv6.isValid()) {
            ipv6_lpm.apply();
        }
    }
}

control MyEgress(inout headers hdr, inout metadata meta,
                 inout standard_metadata_t std) { apply {} }
control MyComputeChecksum(inout headers hdr, inout metadata meta) { apply {} }

control MyDeparser(packet_out pkt, in headers hdr) {
    apply {
        pkt.emit(hdr.packet_in);
        pkt.emit(hdr.ethernet);
        pkt.emit(hdr.ipv4);
        pkt.emit(hdr.ipv6);
    }
}

V1Switch(MyParser(), MyVerifyChecksum(), MyIngress(), MyEgress(),
         MyComputeChecksum(), MyDeparser()) main;
```

The packet source determines how the switch forwards it.

- The ingress control looks up IPv4 packets from hosts in `ipv4_lpm` and IPv6 packets in `ipv6_lpm`. When no entry matches, the table's default action `punt()` writes the ingress port into the `packet_in` header and sends the packet to the CPU port. BMv2 delivers it to the controller as a PacketIn.
- `set_egress_port(port)` is parameterised, so the controller can install routes for any host without a per-host action.
- For a packet from the controller, the switch reads the output port from `hdr.packet_out.egress_port` and removes the controller header before forwarding.

## Step 4: program tables and seed neighbours

Append the following block to `tutorial.py`.

```python
def setup(net: Network) -> None:
    """Pre-seed ARP/ND, install LPM entries on both switches."""
    h1 = net.host("h1")
    h2 = net.host("h2")
    h3 = net.host("h3")
    h4 = net.host("h4")

    # Static ARP/ND. With four hosts on the same /24 and /64, every
    # host can reach every other; seed them all.
    arp_pairs = [
        (h1, "10.0.0.2", "00:00:00:00:00:02"),
        (h1, "10.0.0.3", "00:00:00:00:00:03"),
        (h1, "10.0.0.4", "00:00:00:00:00:04"),
        (h2, "10.0.0.1", "00:00:00:00:00:01"),
        (h2, "10.0.0.3", "00:00:00:00:00:03"),
        (h2, "10.0.0.4", "00:00:00:00:00:04"),
        (h3, "10.0.0.1", "00:00:00:00:00:01"),
        (h3, "10.0.0.2", "00:00:00:00:00:02"),
        (h3, "10.0.0.4", "00:00:00:00:00:04"),
        (h4, "10.0.0.1", "00:00:00:00:00:01"),
        (h4, "10.0.0.2", "00:00:00:00:00:02"),
        (h4, "10.0.0.3", "00:00:00:00:00:03"),
    ]
    for host, ip4, mac in arp_pairs:
        iface = next(iter(host.interfaces))
        host.exec(["ip", "neigh", "replace", ip4, "lladdr", mac,
                   "dev", iface, "nud", "permanent"])
    # Mirror the ARP entries as IPv6 ND.
    for host, ip4, mac in arp_pairs:
        ip6 = "fd00::" + ip4.split(".")[-1]
        iface = next(iter(host.interfaces))
        host.exec(["ip", "-6", "neigh", "replace", ip6, "lladdr", mac,
                   "dev", iface, "nud", "permanent"])

    # Forwarding tables: s1 routes h1/h2 locally, h3/h4 via the
    # backbone (port 3). s2 mirrors.
    s1 = net.switch("s1")
    s2 = net.switch("s2")

    for table_name, dst_prefix, port in [
        ("MyIngress.ipv4_lpm", "10.0.0.1/32", 1),
        ("MyIngress.ipv4_lpm", "10.0.0.2/32", 2),
        ("MyIngress.ipv4_lpm", "10.0.0.3/32", 3),
        ("MyIngress.ipv4_lpm", "10.0.0.4/32", 3),
    ]:
        s1.client.insert_table_entry(
            table=table_name,
            match={"hdr.ipv4.dstAddr": dst_prefix},
            action="MyIngress.set_egress_port",
            params={"port": port},
        )
    for table_name, dst_prefix, port in [
        ("MyIngress.ipv4_lpm", "10.0.0.1/32", 3),
        ("MyIngress.ipv4_lpm", "10.0.0.2/32", 3),
        ("MyIngress.ipv4_lpm", "10.0.0.3/32", 1),
        ("MyIngress.ipv4_lpm", "10.0.0.4/32", 2),
    ]:
        s2.client.insert_table_entry(
            table=table_name,
            match={"hdr.ipv4.dstAddr": dst_prefix},
            action="MyIngress.set_egress_port",
            params={"port": port},
        )
    # Same scheme for IPv6.
    for table_name, dst_prefix, port in [
        ("MyIngress.ipv6_lpm", "fd00::1/128", 1),
        ("MyIngress.ipv6_lpm", "fd00::2/128", 2),
        ("MyIngress.ipv6_lpm", "fd00::3/128", 3),
        ("MyIngress.ipv6_lpm", "fd00::4/128", 3),
    ]:
        s1.client.insert_table_entry(
            table=table_name,
            match={"hdr.ipv6.dstAddr": dst_prefix},
            action="MyIngress.set_egress_port",
            params={"port": port},
        )
    for table_name, dst_prefix, port in [
        ("MyIngress.ipv6_lpm", "fd00::1/128", 3),
        ("MyIngress.ipv6_lpm", "fd00::2/128", 3),
        ("MyIngress.ipv6_lpm", "fd00::3/128", 1),
        ("MyIngress.ipv6_lpm", "fd00::4/128", 2),
    ]:
        s2.client.insert_table_entry(
            table=table_name,
            match={"hdr.ipv6.dstAddr": dst_prefix},
            action="MyIngress.set_egress_port",
            params={"port": port},
        )


if __name__ == "__main__":
    from p4net.cli.main import main
    raise SystemExit(main([__file__]))
```

## Step 5: start the topology

```sh
sudo p4net tutorial.py
```

## Step 6: inspect the network

In the `p4net` shell, list the hosts, check IPv4 and IPv6 connectivity, and inspect the forwarding tables on `s1`.

```
p4net> hosts
name  primary_ip   primary_ip6  interfaces
h1    10.0.0.1/24  fd00::1/64   h1-eth0
h2    10.0.0.2/24  fd00::2/64   h2-eth0
h3    10.0.0.3/24  fd00::3/64   h3-eth0
h4    10.0.0.4/24  fd00::4/64   h4-eth0

p4net> pingall
Pinging 12 host pairs...
3/12 host pairs checked
6/12 host pairs checked
9/12 host pairs checked
H \ H  h1   h2   h3   h4
h1     -    1    1    1
h2     1    -    1    1
h3     1    1    -    1
h4     1    1    1    -
12/12 succeeded

p4net> pingall6
Pinging 12 host pairs...
3/12 host pairs checked
6/12 host pairs checked
9/12 host pairs checked
H \ H  h1   h2   h3   h4
h1     -    1    1    1
h2     1    -    1    1
h3     1    1    -    1
h4     1    1    1    -
12/12 succeeded

p4net> s1 table dump MyIngress.ipv4_lpm
MyIngress.ipv4_lpm (4 entries)
#0
  match:    hdr.ipv4.dstAddr=10.0.0.1/32
  action:   MyIngress.set_egress_port
  params:   port=1

#1
  ...

p4net> s1 table dump MyIngress.ipv6_lpm
MyIngress.ipv6_lpm (4 entries)
#0
  match:    hdr.ipv6.dstAddr=fd00::1/128
  action:   MyIngress.set_egress_port
  params:   port=1
  ...
```

Check the output ports on `s1`. Traffic to `h1` and `h2` should leave on ports 1 and 2 respectively. Traffic to `h3` and `h4` should leave on port 3 toward `s2`. The IPv4 and IPv6 tables use the same ports.

### Receive a PacketIn

With the topology running, open a second terminal. Add a static neighbor entry so `h1` has a destination MAC address for `10.0.0.99`.

```sh
sudo ip netns exec h1 ip neigh replace 10.0.0.99 \
  lladdr 00:00:00:00:00:99 dev h1-eth0 nud permanent
```

In the `p4net` shell, start listening on `s1`.

```text
s1 packet listen count=1 timeout=30
```

When `Waiting for 1 packet on s1` appears, send the probe from the second terminal.

```sh
sudo ip netns exec h1 ping -n -c 1 -W 1 10.0.0.99
```

`s1` finds no match for `10.0.0.99` in `ipv4_lpm`, so it sends the probe to the controller as a PacketIn. The ping times out in the second terminal. The `p4net` shell shows a packet from ingress port 1, where `h1` is connected. The hex bytes vary with the packet.

```text
p4net> s1 packet listen count=1 timeout=30
Waiting for 1 packet on s1 (up to 30s)...
[_pad0=0] [ingress_port=1] 00000000009900000000000108004500005418fc400040010d4a0a0000010a00...
1/1 packets received
```

## Step 7: measure the asymmetric link

The path from `h1` to `h3` adds 50 ms on the first link and 100 ms on the backbone. The reverse path adds no configured delay. Ping measures both directions, so starting from either host gives a round-trip time of about 150 ms.

```
p4net> h1 ping h3 5 3
PING h3 (10.0.0.3)
seq=1  time=151 ms
seq=2  time=151 ms
...
5 sent, 5 received, 0% loss
```

Between `h2` and `h3`, only the 100 ms backbone delay contributes to the RTT. Between `h1` and `h2`, only the 50 ms delay on `h1`'s egress contributes.

## Step 8: visualize

```
p4net> topology graph /tmp/topo.png
/tmp/topo.png
```

P4Net uses Graphviz to save the topology as a PNG. Open `/tmp/topo.png` and compare the host and switch connections with the diagram above.

If `dot` isn't installed, use `format=dot` to emit the source verbatim:

```
p4net> topology graph /tmp/topo.dot format=dot
/tmp/topo.dot
```

When finished, enter `exit` at the `p4net>` prompt to stop the topology and clean up network resources.

## Where to go next

- Browse [nine runnable examples](examples/index.md) for their topology files and run commands.
- See the [topology](api/topo.md), [network](api/network.md) and [control](api/control.md) references for the classes and methods in this example.
- To program switches concurrently from an event loop, see the [async client guide](async-client.md).
