---
description: 一个四主机两交换机的 p4net 教程，覆盖 IPv4 与 IPv6 LPM 转发、非对称链路损伤，以及 CPU 端口数据包 I/O。
---

# 教程

本教程将[快速上手](getting-started/quickstart.md)的拓扑扩展到四台主机和两台交换机。配置 IPv4、IPv6 转发和单向链路时延后，用 PacketIn 查看未匹配到转发表项的报文。

先按[安装指南](getting-started/installation.md)配置外部工具和 p4net 命令行。

## 实验拓扑与目标

```text
h1 --- 1 +----+             +----+ 1 --- h3
         | s1 | 3 ------- 3 | s2 |
h2 --- 2 +----+             +----+ 2 --- h4
```

图中数字是交换机端口号。`s1` 的端口 1、2 分别连接 `h1`、`h2`，`s2` 的端口 1、2 分别连接 `h3`、`h4`。两台交换机通过各自的端口 3 相连。

- 四台主机使用 IPv4 地址 `10.0.0.1`~`10.0.0.4`（`/24`）和 IPv6 地址 `fd00::1`~`fd00::4`（`/64`）。
- 从 `h1` 到 `s1` 的方向增加 50 ms 时延，从 `s1` 到 `s2` 的方向增加 100 ms 时延。反向不增加时延。
- 每台交换机都有两张转发表，`ipv4_lpm` 处理 IPv4，`ipv6_lpm` 处理 IPv6。启动时，`setup(net)` 通过 P4Runtime 下发表项。

在同一目录创建 `tutorial.py` 和 `tutorial.p4`。将步骤 1、2、4 的 Python 代码依次写入 `tutorial.py`，将步骤 3 的 P4 程序写入 `tutorial.p4`。

## 步骤 1：定义拓扑

保存为 `tutorial.py`：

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

两台交换机加载同一份 `tutorial.p4`，共用编译产物。本例将 BMv2 的 CPU 端口设为 510，与下方 P4 程序中的 `CPU_PORT` 一致。

## 步骤 2：配置单向时延 { #步骤-2带非对称延迟的链路 }

将下面的代码追加到 `tutorial.py`。

```python
# 接到 s1 的主机。
topology.add_link(h1, s1, port_b=1, delay_a_to_b="50ms")
topology.add_link(h2, s1, port_b=2)
# 接到 s2 的主机。
topology.add_link(h3, s2, port_b=1)
topology.add_link(h4, s2, port_b=2)
# 骨干链路。
topology.add_link(s1, s2, port_a=3, port_b=3, delay_a_to_b="100ms")
```

`delay_a_to_b` 给 `add_link()` 第一个端点发出的报文增加时延。这里 `h1` 到 `s1` 增加 50 ms，`s1` 到 `s2` 增加 100 ms。两个链路的反向都没有配置额外时延。

## 步骤 3：P4 程序

保存为 `tutorial.p4`：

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

这段程序根据报文的来源决定如何转发。

- 对主机发来的报文，入口处理按 IP 版本查表。IPv4 查 `ipv4_lpm`，IPv6 查 `ipv6_lpm`。如果对应的表没有匹配项，就执行默认动作 `punt()`，把入端口写入 `packet_in` 报头，再将报文送往 CPU 端口。BMv2 将该报文作为 PacketIn 交给控制器。
- `set_egress_port(port)` 带参数，控制器为任意主机安装路由时无需为每台主机定义不同动作。
- 对于控制器发来的报文，交换机从 `hdr.packet_out.egress_port` 读取出端口，转发前移除控制器报头。

## 步骤 4：下发转发表项并配置静态邻居

将下面的代码追加到 `tutorial.py`。

```python
def setup(net: Network) -> None:
    """Pre-seed ARP/ND, install LPM entries on both switches."""
    h1 = net.host("h1")
    h2 = net.host("h2")
    h3 = net.host("h3")
    h4 = net.host("h4")

    # 静态 ARP/ND。四台主机在同一 /24 与 /64 内，每台都能直达
    # 其他三台，因此把全部组合都注入。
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
    # IPv6 ND 镜像 ARP 条目。
    for host, ip4, mac in arp_pairs:
        ip6 = "fd00::" + ip4.split(".")[-1]
        iface = next(iter(host.interfaces))
        host.exec(["ip", "-6", "neigh", "replace", ip6, "lladdr", mac,
                   "dev", iface, "nud", "permanent"])

    # 转发表：s1 本地处理 h1/h2，h3/h4 走骨干（端口 3）；s2 镜像。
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
    # IPv6 同样的方案。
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

## 步骤 5：启动拓扑

```sh
sudo p4net tutorial.py
```

## 步骤 6：检查网络

在 `p4net` Shell 中列出主机，检查 IPv4 和 IPv6 连通性，再查看 `s1` 的转发表。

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

核对 `s1` 上的出端口。发往 `h1` 和 `h2` 的报文应分别从端口 1 和 2 发出，发往 `h3` 和 `h4` 的报文都应从端口 3 发往 `s2`。IPv4 和 IPv6 两张表的端口选择相同。

### 接收 PacketIn

保持拓扑运行，打开第二个终端。添加一条静态邻居记录，为 `h1` 指定 `10.0.0.99` 的目标 MAC 地址。

```sh
sudo ip netns exec h1 ip neigh replace 10.0.0.99 \
  lladdr 00:00:00:00:00:99 dev h1-eth0 nud permanent
```

在 `p4net` Shell 中监听 `s1`。

```text
s1 packet listen count=1 timeout=30
```

看到 `Waiting for 1 packet on s1` 后，在第二个终端发送探测报文。

```sh
sudo ip netns exec h1 ping -n -c 1 -W 1 10.0.0.99
```

`s1` 在 `ipv4_lpm` 中找不到 `10.0.0.99` 的匹配项，因此把探测报文作为 PacketIn 交给控制器。第二个终端的 `ping` 会超时，`p4net` Shell 会显示从端口 1 收到的报文，该端口连接 `h1`。十六进制内容随报文而变化。

```text
p4net> s1 packet listen count=1 timeout=30
Waiting for 1 packet on s1 (up to 30s)...
[_pad0=0] [ingress_port=1] 00000000009900000000000108004500005418fc400040010d4a0a0000010a00...
1/1 packets received
```

## 步骤 7：测量非对称链路

从 `h1` 到 `h3`，第一段链路增加 50 ms，骨干链路再增加 100 ms。反向没有配置额外时延。ping 测的是请求和应答的往返时间，所以从任一端发起 ping，RTT 都约为 150 ms。

```
p4net> h1 ping h3 5 3
PING h3 (10.0.0.3)
seq=1  time=151 ms
seq=2  time=151 ms
...
5 sent, 5 received, 0% loss
```

`h2` 和 `h3` 之间只有骨干链路增加 100 ms 时延，RTT 约为 100 ms。`h1` 和 `h2` 之间的 50 ms 时延来自 `h1` 的出口，RTT 约为 50 ms。

## 步骤 8：可视化

```
p4net> topology graph /tmp/topo.png
/tmp/topo.png
```

P4Net 调用 Graphviz 将拓扑保存为 PNG 图片。打开 `/tmp/topo.png`，可以对照开头的示意图检查主机和交换机的连接。

如果未安装 `dot`，可以直接输出 DOT 源码：

```
p4net> topology graph /tmp/topo.dot format=dot
/tmp/topo.dot
```

完成实验后，在 `p4net>` 提示符下输入 `exit`，关闭拓扑并清理网络资源。

## 延伸阅读

- 九个可运行的拓扑及其启动命令见[示例目录](examples/index.md)。
- 参阅[拓扑 API](api/topo.md)、[网络 API](api/network.md) 和[控制面 API](api/control.md)，了解本例使用的类和方法。
- 要在事件循环中并发配置交换机，可参考[异步客户端指南](async-client.md)。
- 系统学习 P4 语言，可参考中文教程 [p4-language-guide-zh](https://github.com/zhh2001/p4-language-guide-zh)。
