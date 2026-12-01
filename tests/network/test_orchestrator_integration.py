"""End-to-end integration tests for `p4net.network.Network`.

Every test stacks three markers — `integration` (requires root), `requires_p4c`
(needs the `p4c` binary), and `requires_bmv2` (needs `simple_switch_grpc`) —
so the suite is fully gated by the conftest. Run with:

    sudo -E env "PATH=$PATH" pytest \\
      --run-integration --run-p4c --run-bmv2 \\
      -m "integration and requires_p4c and requires_bmv2"

Each test uses random suffixes on every node / interface name so a partial
failure of an earlier run does not collide with this one.
"""

from __future__ import annotations

import asyncio
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

import grpc
import pytest
from p4.v1 import p4runtime_pb2, p4runtime_pb2_grpc
from pyroute2 import netns as namespace_backend
from pytest_mock import MockerFixture

from p4net import Network
from p4net.cli import CommandDispatcher
from p4net.compiler import P4Compiler
from p4net.control import AsyncP4RuntimeClient, ConnectionError, P4RuntimeClient
from p4net.network import NetworkError, RunningHost, _cleanup
from p4net.runtime import BMv2StartupError, LinkError
from p4net.topo import Topology

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_p4c,
    pytest.mark.requires_bmv2,
]

_FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "p4"
_SIMPLE_ROUTING = _FIXTURES / "simple_routing.p4"
_TWO_PORT_SWAP = _FIXTURES / "two_port_swap.p4"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _suffix() -> str:
    return uuid.uuid4().hex[:6]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _list_netns() -> list[str]:
    """Return the names of namespaces currently present on the host."""
    result = subprocess.run(
        ["ip", "-o", "netns", "list"],
        capture_output=True,
        check=False,
        text=True,
    )
    names: list[str] = []
    for line in result.stdout.splitlines():
        # Each line: "name (id: 0)" or "name".
        names.append(line.split()[0])
    return names


def _list_iface_names_root() -> list[str]:
    """Return interface names visible in the root namespace."""
    result = subprocess.run(
        ["ip", "-o", "link", "show"],
        capture_output=True,
        check=False,
        text=True,
    )
    names: list[str] = []
    for line in result.stdout.splitlines():
        # "1: lo: <LOOPBACK,UP,LOWER_UP> ..."
        parts = line.split(":", 2)
        if len(parts) >= 2:
            names.append(parts[1].strip().split("@")[0])
    return names


def _add_static_arp(host: RunningHost, target_ip: str, target_mac: str) -> None:
    iface = next(iter(host.interfaces))
    host.exec(
        [
            "ip",
            "neigh",
            "replace",
            target_ip,
            "lladdr",
            target_mac,
            "dev",
            iface,
            "nud",
            "permanent",
        ]
    )


def _assert_tcp_delivery(sender: RunningHost, receiver: RunningHost, target_ip: str) -> None:
    server_code = """
import socket
import sys

with socket.create_server((sys.argv[1], 0)) as server:
    server.settimeout(10)
    print(server.getsockname()[1], flush=True)
    connection, _ = server.accept()
    with connection:
        connection.sendall(b'tcp through BMv2')
"""
    client_code = """
import socket
import sys

with socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=3) as connection:
    with connection.makefile('rb') as stream:
        sys.stdout.buffer.write(stream.read())
"""
    with receiver.popen(
        [sys.executable, "-c", server_code, target_ip], stdout=subprocess.PIPE
    ) as server:
        assert server.stdout is not None
        assert select.select([server.stdout], [], [], 5)[0], "TCP listener did not start"
        port = str(int(server.stdout.readline()))
        result = sender.exec(
            [sys.executable, "-c", client_code, target_ip, port],
            capture_output=True,
            check=False,
            timeout=5,
        )
        assert result.returncode == 0, result.stderr.decode()
        assert result.stdout == b"tcp through BMv2"
        assert server.wait(timeout=5) == 0


# ---------------------------------------------------------------------------
# 1. Single host
# ---------------------------------------------------------------------------


def test_single_host_loopback(tmp_path: Path) -> None:
    """A single-host topology brings up a namespace with `lo` up; pinging
    127.0.0.1 (loopback's canonical IP) confirms the namespace was created
    and `lo` was brought up.
    """
    suffix = _suffix()
    h1 = f"h{suffix}"
    topo = Topology()
    topo.add_host(h1, ip="10.0.0.1/24")
    ns_before = set(_list_netns())
    with Network(topo, log_dir=tmp_path / "logs") as net:
        host = net.host(h1)
        assert host.ping("127.0.0.1") is True
    # After context manager exits, the namespace should be gone.
    assert h1 not in _list_netns()
    assert set(_list_netns()) - ns_before == set()


def test_external_controller_installs_pipeline_and_forwards(tmp_path: Path) -> None:
    suffix = _suffix()
    h1, h2, s1 = f"a{suffix}", f"b{suffix}", f"s{suffix}"
    mac1, mac2 = "00:00:00:00:00:01", "00:00:00:00:00:02"
    topology = Topology()
    topology.add_host(h1, ip="10.0.0.1/24", mac=mac1)
    topology.add_host(h2, ip="10.0.0.2/24", mac=mac2)
    topology.add_switch(s1, device_id=1, grpc_port=_free_port(), thrift_port=_free_port())
    topology.add_link(h1, s1, port_b=1)
    topology.add_link(h2, s1, port_b=2)
    artifacts = P4Compiler(cache_dir=tmp_path / "cache").compile(_TWO_PORT_SWAP)
    with Network(topology, log_dir=tmp_path / "logs", external_controller=True) as net:
        switch = net.switch(s1).bmv2
        with grpc.insecure_channel(switch.grpc_address) as channel:
            stub = p4runtime_pb2_grpc.P4RuntimeStub(channel)
            request = p4runtime_pb2.GetForwardingPipelineConfigRequest(device_id=1)
            try:
                config = stub.GetForwardingPipelineConfig(request, timeout=3)
            except grpc.RpcError as error:
                assert error.code() is grpc.StatusCode.FAILED_PRECONDITION
            else:
                assert not config.config.HasField("p4info")

        _add_static_arp(net.host(h1), "10.0.0.2", mac2)
        _add_static_arp(net.host(h2), "10.0.0.1", mac1)
        assert not net.ping(h1, h2, timeout=1)
        with P4RuntimeClient(switch.grpc_address, device_id=1, election_id=(0, 1)) as external:
            assert external.is_connected()
            external.set_pipeline_config(bmv2_json=artifacts.bmv2_json, p4info=artifacts.p4info)
            assert net.ping(h1, h2)

    assert not switch.is_running()
    assert {h1, h2}.isdisjoint(_list_netns())


def test_default_action_controls_table_misses(tmp_path: Path) -> None:
    suffix = _suffix()
    h1, h2, s1 = f"a{suffix}", f"b{suffix}", f"s{suffix}"
    mac1, mac2 = "00:00:00:00:00:01", "00:00:00:00:00:02"
    topology = Topology()
    topology.add_host(h1, ip="10.0.0.1/24", mac=mac1)
    topology.add_host(h2, ip="10.0.0.2/24", mac=mac2)
    with socket.socket() as grpc_socket, socket.socket() as thrift_socket:
        grpc_socket.bind(("127.0.0.1", 0))
        thrift_socket.bind(("127.0.0.1", 0))
        topology.add_switch(
            s1,
            _SIMPLE_ROUTING,
            grpc_port=grpc_socket.getsockname()[1],
            thrift_port=thrift_socket.getsockname()[1],
        )
    topology.add_link(h1, s1, port_b=1)
    topology.add_link(h2, s1, port_b=2)
    table, action = "MyIngress.ipv4_lpm", "MyIngress.set_egress_port"
    initial = ("NoAction", {})
    forwarding = (action, {"port": b"\x02"})

    with Network(topology, log_dir=tmp_path / "logs") as net:
        _add_static_arp(net.host(h1), "10.0.0.2", mac2)
        _add_static_arp(net.host(h2), "10.0.0.1", mac1)
        switch = net.switch(s1)
        client = switch.client
        client.insert_table_entry(table, {"hdr.ipv4.dstAddr": "10.0.0.1/32"}, action, {"port": 1})
        routes = client.list_table_entries(table)

        assert client.get_default_action(table) == initial
        assert not net.ping(h1, h2, timeout=1)
        client.set_default_action(table, action, {"port": 2})
        assert client.get_default_action(table) == forwarding
        assert client.list_table_entries(table) == routes
        assert net.ping(h1, h2)
        client.reset_default_action(table)
        assert client.get_default_action(table) == initial

        async def change_with_async_client() -> None:
            async with AsyncP4RuntimeClient(
                ("127.0.0.1", switch.bmv2.grpc_port),
                device_id=client.device_id,
                election_id=(client.election_id[0] + 1, 0),
                info_index=client.index,
            ) as controller:
                assert await controller.get_default_action(table) == initial
                await controller.set_default_action(table, action, {"port": 2})
                assert await controller.get_default_action(table) == forwarding
                assert await asyncio.to_thread(net.ping, h1, h2)
                await controller.reset_default_action(table)
                assert await controller.get_default_action(table) == initial

        asyncio.run(change_with_async_client())
        assert client.list_table_entries(table) == routes
        assert not net.ping(h1, h2, timeout=1)


# ---------------------------------------------------------------------------
# 2. Two hosts via one switch with table programming
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("entry", ["start", "astart"])
@pytest.mark.parametrize("close_before_retry", [False, True])
async def test_startup_rollback_continues_after_sync_client_retirement_fails(
    tmp_path: Path,
    mocker: MockerFixture,
    caplog: pytest.LogCaptureFixture,
    entry: str,
    close_before_retry: bool,
) -> None:
    suffix = _suffix()
    switch, host = f"s{suffix}", f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(switch, _SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    origin = OSError("pipeline verification failed")
    startup_error = ValueError("startup failed")
    rollback_error = OSError("could not retire sync client")
    start, retire = net._do_start, P4RuntimeClient._retire
    switches = []

    def fail_startup() -> None:
        start()
        switches.append(net.switch(switch))
        raise startup_error from origin

    def fail_first_retirement(client: P4RuntimeClient) -> None:
        if attempt.call_count == 1:
            raise rollback_error
        retire(client)

    mocker.patch.object(net, "_do_start", side_effect=fail_startup)
    attempt = mocker.patch.object(
        P4RuntimeClient, "_retire", autospec=True, side_effect=fail_first_retirement
    )
    try:
        with pytest.raises(ValueError, match="startup failed") as raised:
            if entry == "start":
                await asyncio.to_thread(net.start)
            else:
                await net.astart()
        assert raised.value is startup_error and startup_error.__cause__ is origin
        assert str(rollback_error) in caplog.text
        (sw,) = switches
        assert net._clients == {switch: sw.client} and net in _cleanup._ACTIVE
        assert not net.is_running and not sw.bmv2.is_running()
        assert not net._veth_pairs and host not in _list_netns()
        attempt.assert_called_once_with(sw.client)

        if close_before_retry:
            await asyncio.to_thread(sw.client.disconnect)
            assert not sw.client._has_channel
            with pytest.raises(NetworkError, match="Network shutdown is still running"):
                await net.astart()

        await net.astop()
        assert attempt.call_count == 2 and attempt.call_args.args == (sw.client,)
        assert not sw.client._has_channel and net not in _cleanup._ACTIVE
    finally:
        await net.astop()


@pytest.mark.parametrize("retry", ["network", "client", "hook"])
def test_network_shutdown_reports_and_retries_sync_channel_close_failure(
    tmp_path: Path, mocker: MockerFixture, retry: str
) -> None:
    suffix = _suffix()
    switch, host = f"s{suffix}", f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(switch, _SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    net.start()
    sw = net.switch(switch)
    client = sw.client
    channel = client._channel
    close = channel.close
    failure = RuntimeError("gRPC close failed")
    close_calls = 0

    def fail_first_close() -> None:
        nonlocal close_calls
        close_calls += 1
        if close_calls == 1:
            raise failure
        close()

    try:
        mocker.patch.object(channel, "close", side_effect=fail_first_close)
        with pytest.raises(
            NetworkError, match=f"could not close gRPC channel for '{switch}'"
        ) as raised:
            net.stop()
        assert isinstance(raised.value.__cause__, ConnectionError)
        assert raised.value.__cause__.__cause__ is failure
        assert not net.is_running and not sw.bmv2.is_running()
        assert host not in _list_netns()
        assert client._channel is channel
        assert (
            channel._channel.check_connectivity_state(False)
            != grpc.ChannelConnectivity.SHUTDOWN.value[0]
        )
        with pytest.raises(NetworkError, match="Network shutdown is still running"):
            net.start()

        if retry == "hook":
            _cleanup._run_cleanup()
        elif retry == "network":
            net.stop()
        else:
            client.disconnect()
        assert client._channel is None
        assert close_calls == 2

        if retry != "client":
            assert net not in _cleanup._ACTIVE

        async def restart() -> None:
            await net.astart()
            try:
                assert net.switch(switch) is not sw
                assert _cleanup._SIGNAL_LOOPS[signal.SIGTERM] is asyncio.get_running_loop()
            finally:
                await net.astop()

        asyncio.run(restart())
        assert net not in _cleanup._ACTIVE
    finally:
        net.stop()
        close()


@pytest.mark.parametrize("closed_before_error", [False, True])
def test_network_shutdown_handles_unexpected_sync_disconnect_errors(
    tmp_path: Path, mocker: MockerFixture, closed_before_error: bool
) -> None:
    suffix = _suffix()
    switch, host = f"s{suffix}", f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(switch, _SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    net.start()
    sw = net.switch(switch)
    client = sw.client
    channel = client._channel
    disconnect, close = client.disconnect, channel.close
    failure = OSError("unexpected synchronous disconnect failure")
    allow_close = threading.Event()

    def close_for_retry() -> None:
        if not allow_close.is_set():
            raise RuntimeError("hold the channel open during automatic stream teardown")
        close()

    def disconnect_with_error() -> None:
        if closed_before_error or attempt.call_count > 1:
            disconnect()
        if attempt.call_count == 1:
            raise failure

    try:
        if not closed_before_error:
            mocker.patch.object(channel, "close", side_effect=close_for_retry)
        attempt = mocker.patch.object(client, "disconnect", side_effect=disconnect_with_error)
        if closed_before_error:
            net.stop()
            assert client._channel is None and net not in _cleanup._ACTIVE
        else:
            with pytest.raises(
                NetworkError, match=f"could not close gRPC channel for '{switch}'"
            ) as raised:
                net.stop()
            assert isinstance(raised.value.__cause__, ConnectionError)
            assert raised.value.__cause__.__cause__ is failure
            assert net._clients == {switch: client} and net in _cleanup._ACTIVE
            assert client._channel is channel
            assert (
                channel._channel.check_connectivity_state(False)
                != grpc.ChannelConnectivity.SHUTDOWN.value[0]
            )

        assert not net.is_running and not sw.bmv2.is_running()
        assert host not in _list_netns()
        allow_close.set()
        net.stop()
        assert attempt.call_count == (1 if closed_before_error else 2)
        assert client._channel is None and not net._clients and net not in _cleanup._ACTIVE
    finally:
        allow_close.set()
        try:
            net.stop()
        finally:
            disconnect()


def test_shutdown_refuses_connect_on_retained_sync_client(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    suffix = _suffix()
    host, switch = f"h{suffix}", f"s{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(switch, _SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(host, switch, port_b=1)
    compiler = P4Compiler(cache_dir=tmp_path / "compiler")
    net = Network(topo, compiler=compiler, log_dir=tmp_path / "logs")
    with net:
        sw = net.switch(switch)
        client = sw.client
        stopping, release = threading.Event(), threading.Event()
        stop_bmv2 = sw.bmv2.stop

        def pause_before_stopping_bmv2() -> None:
            stopping.set()
            release.wait(timeout=5.0)
            stop_bmv2()

        try:
            client.disconnect()
            client.connect(timeout=2.0)
            assert client.is_connected()
            make_channel = mocker.spy(grpc, "insecure_channel")
            mocker.patch.object(sw.bmv2, "stop", side_effect=pause_before_stopping_bmv2)
            with ThreadPoolExecutor(max_workers=1) as worker:
                shutdown = worker.submit(net.stop)
                try:
                    assert stopping.wait(timeout=3.0)
                    assert sw.bmv2.is_running()
                    assert not client.is_connected()
                    with pytest.raises(ConnectionError, match="network shutdown"):
                        client.connect(timeout=2.0)
                finally:
                    release.set()
                shutdown.result(timeout=3.0)
            make_channel.assert_not_called()
            assert client._channel is None
            assert client._stream_thread is None
        finally:
            client.disconnect()

    with net:
        replacement = net.switch(switch).client
        assert replacement is not client and replacement.is_connected()
        with pytest.raises(ConnectionError, match="network shutdown"):
            client.connect(timeout=2.0)


def test_two_hosts_one_switch_with_table_programming(tmp_path: Path) -> None:
    suffix = _suffix()
    h1, h2, s1 = f"h{suffix}a", f"h{suffix}b", f"s{suffix}"
    topo = Topology()
    topo.add_host(h1, ip="10.0.0.1/24", mac="00:00:00:00:00:01")
    topo.add_host(h2, ip="10.0.0.2/24", mac="00:00:00:00:00:02")
    topo.add_switch(
        s1,
        p4_src=_SIMPLE_ROUTING,
        grpc_port=_free_port(),
        thrift_port=_free_port(),
    )
    topo.add_link(h1, s1, port_b=1)
    topo.add_link(h2, s1, port_b=2)
    with Network(topo, log_dir=tmp_path / "logs", pcap_dir=tmp_path / "pcaps") as net:
        h_a = net.host(h1)
        h_b = net.host(h2)
        # Static ARP both directions.
        _add_static_arp(h_a, "10.0.0.2", "00:00:00:00:00:02")
        _add_static_arp(h_b, "10.0.0.1", "00:00:00:00:00:01")
        # Push two table entries (one per direction).
        sw = net.switch(s1)
        sw.client.insert_table_entry(
            "MyIngress.ipv4_lpm",
            {"hdr.ipv4.dstAddr": "10.0.0.2/32"},
            "MyIngress.set_egress_port",
            {"port": 2},
        )
        sw.client.insert_table_entry(
            "MyIngress.ipv4_lpm",
            {"hdr.ipv4.dstAddr": "10.0.0.1/32"},
            "MyIngress.set_egress_port",
            {"port": 1},
        )
        # Ping should now succeed.
        assert net.ping(h1, h2, count=2, timeout=2.0) is True
        # The egress-port-2 cell of the counter should be non-zero.
        from p4net.control import CounterData

        cell = sw.client.read_counter("MyIngress.ingress_pkts", 2)
        assert isinstance(cell, CounterData)
        assert cell.packet_count >= 1


@pytest.mark.parametrize("ipv6", [False, True])
def test_fractional_ping_timeout_preserves_probe_count(tmp_path: Path, ipv6: bool) -> None:
    suffix = _suffix()
    h1, h2, s1 = f"h{suffix}a", f"h{suffix}b", f"s{suffix}"
    topo = Topology()
    topo.add_host(h1, ip="10.0.0.1/24", ip6="fd00::1/64", mac="00:00:00:00:00:01")
    topo.add_host(h2, ip="10.0.0.2/24", ip6="fd00::2/64", mac="00:00:00:00:00:02")
    with socket.socket() as grpc, socket.socket() as thrift:
        grpc.bind(("127.0.0.1", 0))
        thrift.bind(("127.0.0.1", 0))
        topo.add_switch(
            s1,
            _TWO_PORT_SWAP,
            grpc_port=grpc.getsockname()[1],
            thrift_port=thrift.getsockname()[1],
        )
    topo.add_link(h1, s1, port_b=1)
    topo.add_link(h2, s1, port_b=2)
    compiler = P4Compiler(cache_dir=tmp_path / "compiler")
    with Network(topo, log_dir=tmp_path / "logs", compiler=compiler) as net:
        family = "-6" if ipv6 else "-4"
        addresses = ["fd00::1", "fd00::2"] if ipv6 else ["10.0.0.1", "10.0.0.2"]
        for source, address, mac in (
            (h1, addresses[1], "00:00:00:00:00:02"),
            (h2, addresses[0], "00:00:00:00:00:01"),
        ):
            net.host(source).exec(
                [
                    "ip",
                    family,
                    "neigh",
                    "replace",
                    address,
                    "lladdr",
                    mac,
                    "dev",
                    f"{source}-eth0",
                    "nud",
                    "permanent",
                ]
            )
        assert net.ping(h1, addresses[1], count=3, timeout=0.25) is True
        verb = "ping6" if ipv6 else "ping"
        assert CommandDispatcher(net).dispatch(f"{h2} {verb} {h1} 3 0.25") == "OK"


@pytest.mark.parametrize("capture_enabled", [False, True])
def test_per_switch_packet_capture(tmp_path: Path, capture_enabled: bool) -> None:
    suffix = _suffix()
    h1, h2 = f"h{suffix}a", f"h{suffix}b"
    s1, s2 = f"s{suffix}a", f"s{suffix}b"
    topo = Topology()
    topo.add_host(h1, ip="10.0.0.1/24")
    topo.add_host(h2, ip="10.0.0.2/24")
    topo.add_switch(s1, p4_src=_TWO_PORT_SWAP, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_switch(
        s2,
        p4_src=_TWO_PORT_SWAP,
        grpc_port=_free_port(),
        thrift_port=_free_port(),
        pcap_enabled=False,
    )
    topo.add_link(h1, s1, port_b=1)
    topo.add_link(s1, s2, port_a=2, port_b=1)
    topo.add_link(s2, h2, port_a=2)
    pcap_dir = tmp_path / "pcaps"
    marker = b"p4net-pcap-test"
    with Network(
        topo,
        log_dir=tmp_path / "logs",
        pcap_dir=pcap_dir if capture_enabled else None,
        compiler=P4Compiler(cache_dir=tmp_path / "compiler"),
    ) as net:
        net.host(h1).exec(
            ["ping", "-n", "-c", "1", "-W", "2", "-p", marker.hex(), "10.0.0.2"],
            capture_output=True,
            timeout=5,
        )
        assert net.ping(h2, h1) is True

    captures = list(pcap_dir.glob("*.pcap"))
    expected = (
        {f"{s1}-eth{port}_{direction}.pcap" for port in (1, 2) for direction in ("in", "out")}
        if capture_enabled
        else set()
    )
    assert {path.name for path in captures} == expected
    for path in captures:
        assert marker in path.read_bytes(), path


# ---------------------------------------------------------------------------
# 3. Link impairment kills connectivity
# ---------------------------------------------------------------------------


def test_link_impairment_drops_all_traffic(tmp_path: Path) -> None:
    """Build the same topology as test 2 but with 100% loss on h1's link.
    Ping must fail. We build with the impairment from the start (rebuild
    semantics) rather than mutating a running Network.
    """
    suffix = _suffix()
    h1, h2, s1 = f"h{suffix}a", f"h{suffix}b", f"s{suffix}"
    topo = Topology()
    topo.add_host(h1, ip="10.0.0.1/24", mac="00:00:00:00:00:01")
    topo.add_host(h2, ip="10.0.0.2/24", mac="00:00:00:00:00:02")
    topo.add_switch(
        s1,
        p4_src=_SIMPLE_ROUTING,
        grpc_port=_free_port(),
        thrift_port=_free_port(),
    )
    topo.add_link(h1, s1, port_b=1, loss_pct=100.0)
    topo.add_link(h2, s1, port_b=2)
    with Network(topo, log_dir=tmp_path / "logs") as net:
        _add_static_arp(net.host(h1), "10.0.0.2", "00:00:00:00:00:02")
        _add_static_arp(net.host(h2), "10.0.0.1", "00:00:00:00:00:01")
        sw = net.switch(s1)
        sw.client.insert_table_entry(
            "MyIngress.ipv4_lpm",
            {"hdr.ipv4.dstAddr": "10.0.0.2/32"},
            "MyIngress.set_egress_port",
            {"port": 2},
        )
        sw.client.insert_table_entry(
            "MyIngress.ipv4_lpm",
            {"hdr.ipv4.dstAddr": "10.0.0.1/32"},
            "MyIngress.set_egress_port",
            {"port": 1},
        )
        assert net.ping(h1, h2, count=2, timeout=2.0) is False


# ---------------------------------------------------------------------------
# 4. Crash recovery: external SIGKILL does not break stop()
# ---------------------------------------------------------------------------


def test_stop_after_external_bmv2_kill(tmp_path: Path) -> None:
    suffix = _suffix()
    h1, s1 = f"h{suffix}", f"s{suffix}"
    topo = Topology()
    topo.add_host(h1, ip="10.0.0.1/24")
    topo.add_switch(
        s1,
        p4_src=_SIMPLE_ROUTING,
        grpc_port=_free_port(),
        thrift_port=_free_port(),
    )
    topo.add_link(h1, s1, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    net.start()
    try:
        pid = net.switch(s1).bmv2.pid
        assert pid is not None
        os.kill(pid, signal.SIGKILL)
        # Give the kernel a moment to reap.
        time.sleep(0.5)
    finally:
        # stop() must not raise even though BMv2 is already gone.
        net.stop()
    assert h1 not in _list_netns()


def test_network_reports_and_retries_xterm_cleanup_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
) -> None:
    terminal = tmp_path / "xterm"
    terminal.write_text("#!/bin/sh\nexec sleep 60\n", encoding="utf-8")
    terminal.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    monkeypatch.setenv("DISPLAY", ":0")
    suffix = _suffix()
    hostname, switch = f"h{suffix}", f"s{suffix}"
    topo = Topology()
    topo.add_host(hostname, ip="10.0.0.1/24")
    topo.add_switch(switch, _SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(hostname, switch, port_b=1)

    with Network(topo, log_dir=tmp_path / "logs") as net:
        host = net.host(hostname)
        bmv2 = net.switch(switch).bmv2
        terminal_process = net.xterm(host)
        failure = PermissionError("could not terminate terminal")
        terminate = terminal_process.terminate

        def fail_once() -> None:
            if attempt.call_count == 1:
                raise failure
            terminate()

        attempt = mocker.patch.object(terminal_process, "terminate", side_effect=fail_once)
        try:
            with pytest.raises(
                NetworkError, match=rf"could not stop xterm processes.*{terminal_process.pid}"
            ) as raised:
                net.stop()
            assert raised.value.__cause__ is failure
            assert terminal_process.poll() is None
            assert net._spawned_processes == [terminal_process]
            assert net._registered
            assert not net._veth_pairs and not host.namespace.exists and not bmv2.is_running()
            with pytest.raises(NetworkError, match="Network shutdown is still running"):
                net.start()
            with pytest.raises(NetworkError, match="Network is shutting down or has stopped"):
                net.xterm(host)

            asyncio.run(net.astop())
            assert attempt.call_count == 2
            assert terminal_process.wait(timeout=1) != 0
            assert not net._spawned_processes
            net.start()
        finally:
            terminal_process.kill()
            terminal_process.wait(timeout=2)


def test_network_reports_and_retries_host_command_cleanup_failure(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    suffix = _suffix()
    hostname, switch = f"h{suffix}", f"s{suffix}"
    topo = Topology()
    topo.add_host(hostname, ip="10.0.0.1/24")
    topo.add_switch(switch, _SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(hostname, switch, port_b=1)

    with Network(topo, log_dir=tmp_path / "logs") as net, ExitStack() as cleanup:
        host = net.host(hostname)
        bmv2 = net.switch(switch).bmv2
        with (
            net._host_command(host, ["sleep", "60"]) as command,
            net._host_command(host, ["sleep", "60"]) as other,
        ):
            stop_group = command._stop_group
            cleanup.callback(stop_group)
            cleanup.callback(other._stop_group)
            failure = PermissionError("could not stop command")

            def fail_once() -> None:
                if attempt.call_count == 1:
                    raise failure
                stop_group()

            attempt = mocker.patch.object(command, "_stop_group", side_effect=fail_once)
            with pytest.raises(
                NetworkError, match=rf"could not stop host command processes.*{command.pid}"
            ) as raised:
                net.stop()
            assert raised.value.__cause__ is failure
            assert other.wait(timeout=1) != 0

        assert command.poll() is None
        assert net._host_commands == {command}
        assert not net._namespaces and not net._veth_pairs
        assert not host.namespace.exists and not bmv2.is_running()
        assert not net.is_running
        with pytest.raises(NetworkError, match="Network shutdown is still running"):
            net.start()
        with (
            pytest.raises(NetworkError, match="Network is shutting down or has stopped"),
            net._host_command(host, ["true"]),
        ):
            pytest.fail("spawned a command after shutdown began")

        asyncio.run(net.astop())
        assert attempt.call_count == 2
        assert command.wait(timeout=1) != 0
        assert not net._host_commands
        net.start()


def test_network_reports_and_retries_namespace_destroy_failure(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    suffix = _suffix()
    host, other_host, switch = f"h{suffix}a", f"h{suffix}b", f"s{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_host(other_host, ip="10.0.0.2/24")
    topo.add_switch(switch, _SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(host, switch, port_b=1)
    topo.add_link(other_host, switch, port_b=2)
    net = Network(topo, log_dir=tmp_path / "logs")
    net.start()
    ns = net.host(host).namespace
    bmv2 = net.switch(switch).bmv2
    remove = namespace_backend.remove
    attempts = 0
    failure = PermissionError("could not remove namespace")

    def fail_first_remove(name: str) -> None:
        nonlocal attempts
        if name == host:
            attempts += 1
            if attempts == 1:
                raise failure
        remove(name)

    try:
        mocker.patch.object(namespace_backend, "remove", side_effect=fail_first_remove)
        with pytest.raises(
            NetworkError, match=f"could not destroy host namespaces '{host}'"
        ) as raised:
            net.stop()
        assert raised.value.__cause__ is failure
        assert net._namespaces == {host: ns}
        assert ns.exists and other_host not in _list_netns()
        assert not net.is_running and not bmv2.is_running()
        assert not net._veth_pairs
        assert f"{switch}-eth1" not in _list_iface_names_root()
        with pytest.raises(NetworkError, match="Network shutdown is still running"):
            net.start()

        asyncio.run(net.astop())
        assert attempts == 2 and not ns.exists
        net.start()
        assert net.host(host).namespace is not ns
    finally:
        try:
            net.stop()
        finally:
            if ns.exists:
                remove(host)


@pytest.mark.parametrize("host_link", [False, True])
def test_network_reports_and_retries_veth_destroy_failure(
    tmp_path: Path, mocker: MockerFixture, host_link: bool
) -> None:
    suffix = _suffix()
    host, other_host = f"h{suffix}a", f"h{suffix}b"
    switch, other_switch = f"s{suffix}a", f"s{suffix}b"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_host(other_host, ip="10.0.0.2/24")
    topo.add_switch(switch, _SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(host, switch, port_b=1)
    topo.add_link(other_host, switch, port_b=2)
    if not host_link:
        topo.add_switch(
            other_switch, _SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port()
        )
        topo.add_link(switch, other_switch, port_a=3, port_b=1)

    net = Network(topo, log_dir=tmp_path / "logs")
    net.start()
    pair = net._veth_pairs[0 if host_link else -1]
    destroy = pair.destroy
    failure = LinkError("injected interface deletion failure")
    switches = tuple(net.switches.values())

    def fail_once() -> None:
        if attempt.call_count == 1:
            raise failure
        destroy()

    attempt = mocker.patch.object(pair, "destroy", side_effect=fail_once)
    try:
        with pytest.raises(NetworkError, match="could not destroy veth") as raised:
            net.stop()
        assert pair.name_a in str(raised.value) and pair.name_b in str(raised.value)
        assert raised.value.__cause__ is failure
        assert net._veth_pairs == [pair]
        assert all(not sw.bmv2.is_running() for sw in switches)
        assert other_host not in _list_netns()
        assert (host in _list_netns()) == host_link
        assert pair.name_b in _list_iface_names_root()
        with pytest.raises(NetworkError, match="Network shutdown is still running"):
            net.start()

        asyncio.run(net.astop())
        assert attempt.call_count == 2
        assert host not in _list_netns()
        assert pair.name_b not in _list_iface_names_root()
        net.start()
        assert net.is_running
    finally:
        try:
            net.stop()
        finally:
            if pair.name_b in _list_iface_names_root():
                destroy()


def test_network_reports_and_retries_bmv2_stop_failure(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    suffix = _suffix()
    host, switch = f"h{suffix}", f"s{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(switch, _SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    net.start()
    bmv2 = net.switch(switch).bmv2
    proc = bmv2._proc
    assert proc is not None
    terminate = proc.terminate
    failure = PermissionError("could not signal BMv2")
    attempts = 0

    def fail_first_terminate() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise failure
        terminate()

    try:
        mocker.patch.object(proc, "terminate", side_effect=fail_first_terminate)
        with pytest.raises(
            NetworkError, match=f"could not stop BMv2 process for '{switch}'"
        ) as raised:
            net.stop()
        assert raised.value.__cause__ is failure
        assert bmv2.is_running() and bmv2._proc is proc
        assert not net.is_running and not net.switches
        assert host not in _list_netns()
        assert f"{switch}-eth1" not in _list_iface_names_root()
        with pytest.raises(NetworkError, match="Network shutdown is still running"):
            net.start()

        asyncio.run(net.astop())
        assert attempts == 2
        assert proc.poll() is not None
        net.start()
        assert net.switch(switch).bmv2 is not bmv2
    finally:
        try:
            net.stop()
        finally:
            bmv2.stop()


# ---------------------------------------------------------------------------
# 5. Multi-switch chain (no table programming needed)
# ---------------------------------------------------------------------------


def test_multi_switch_chain_with_two_port_swap(tmp_path: Path) -> None:
    suffix = _suffix()
    h1, h2, s1, s2 = f"h{suffix}a", f"h{suffix}b", f"s{suffix}a", f"s{suffix}b"
    topo = Topology()
    topo.add_host(h1, ip="10.0.0.1/24", mac="00:00:00:00:00:01")
    topo.add_host(h2, ip="10.0.0.2/24", mac="00:00:00:00:00:02")
    topo.add_switch(
        s1,
        p4_src=_TWO_PORT_SWAP,
        grpc_port=_free_port(),
        thrift_port=_free_port(),
    )
    topo.add_switch(
        s2,
        p4_src=_TWO_PORT_SWAP,
        grpc_port=_free_port(),
        thrift_port=_free_port(),
    )
    # h1<->s1.port1, s1.port2<->s2.port1, s2.port2<->h2
    topo.add_link(h1, s1, port_b=1)
    topo.add_link(s1, s2, port_a=2, port_b=1)
    topo.add_link(s2, h2, port_a=2)
    with Network(topo, log_dir=tmp_path / "logs") as net:
        _add_static_arp(net.host(h1), "10.0.0.2", "00:00:00:00:00:02")
        _add_static_arp(net.host(h2), "10.0.0.1", "00:00:00:00:00:01")
        # Two sequential pings to give counters/flows time to settle.
        assert net.ping(h1, h2, count=3, timeout=3.0) is True
        _assert_tcp_delivery(net.host(h1), net.host(h2), "10.0.0.2")
        _assert_tcp_delivery(net.host(h2), net.host(h1), "10.0.0.1")
        # boot_timestamp_us: both switches expose plausible wall-clock μs,
        # and they differ (two distinct processes started sequentially).
        import time

        now_us = time.time_ns() // 1000
        s1_boot = net.switch(s1).boot_timestamp_us
        s2_boot = net.switch(s2).boot_timestamp_us
        assert s1_boot > 1_700_000_000_000_000  # post-2023
        assert s2_boot > 1_700_000_000_000_000
        assert abs(now_us - s1_boot) < 60_000_000  # within 60s
        assert abs(now_us - s2_boot) < 60_000_000
        assert s1_boot != s2_boot

        # Network.boot_timestamps mirrors the per-switch values.
        ts_map = net.boot_timestamps
        assert set(ts_map.keys()) == {s1, s2}
        assert ts_map[s1] == s1_boot
        assert ts_map[s2] == s2_boot


# ---------------------------------------------------------------------------
# 6. pingall across three hosts
# ---------------------------------------------------------------------------


def test_pingall_three_hosts(tmp_path: Path) -> None:
    suffix = _suffix()
    names = [f"h{suffix}{i}" for i in ("a", "b", "c")]
    macs = ["00:00:00:00:00:0a", "00:00:00:00:00:0b", "00:00:00:00:00:0c"]
    ips = ["10.0.0.1/24", "10.0.0.2/24", "10.0.0.3/24"]
    s1 = f"s{suffix}"
    topo = Topology()
    for name, ip, mac in zip(names, ips, macs, strict=True):
        topo.add_host(name, ip=ip, mac=mac)
    topo.add_switch(
        s1,
        p4_src=_SIMPLE_ROUTING,
        grpc_port=_free_port(),
        thrift_port=_free_port(),
    )
    for i, name in enumerate(names, start=1):
        topo.add_link(name, s1, port_b=i)
    with Network(topo, log_dir=tmp_path / "logs") as net:
        # Static ARP for every (src, dst) pair.
        host_objs = [net.host(n) for n in names]
        for src in host_objs:
            for dst, dst_mac in zip(host_objs, macs, strict=True):
                if src is dst:
                    continue
                _add_static_arp(src, dst.primary_ip, dst_mac)  # type: ignore[arg-type]
        # Push table entries: for each host, install a /32 route to its port.
        sw = net.switch(s1)
        for i, name in enumerate(names, start=1):
            host = net.host(name)
            sw.client.insert_table_entry(
                "MyIngress.ipv4_lpm",
                {"hdr.ipv4.dstAddr": f"{host.primary_ip}/32"},
                "MyIngress.set_egress_port",
                {"port": i},
            )
        result = net.pingall(count=2, timeout=3.0)
        # Every ordered pair of distinct hosts.
        expected_keys = {(a, b) for a in names for b in names if a != b}
        assert set(result.keys()) == expected_keys
        assert all(result.values()), f"pingall had failures: {result}"


# ---------------------------------------------------------------------------
# 7. Context-manager body raises; namespaces and veths still get cleaned up
# ---------------------------------------------------------------------------


def test_context_manager_cleans_up_on_exception(tmp_path: Path) -> None:
    suffix = _suffix()
    h1, h2, s1 = f"h{suffix}a", f"h{suffix}b", f"s{suffix}"
    topo = Topology()
    topo.add_host(h1, ip="10.0.0.1/24", mac="00:00:00:00:00:01")
    topo.add_host(h2, ip="10.0.0.2/24", mac="00:00:00:00:00:02")
    topo.add_switch(
        s1,
        p4_src=_SIMPLE_ROUTING,
        grpc_port=_free_port(),
        thrift_port=_free_port(),
    )
    topo.add_link(h1, s1, port_b=1)
    topo.add_link(h2, s1, port_b=2)
    iface_a = f"{h1}-eth0"
    iface_b = f"{h2}-eth0"
    sw_iface_1 = f"{s1}-eth1"
    sw_iface_2 = f"{s1}-eth2"
    netns_before = set(_list_netns())
    iface_before = set(_list_iface_names_root())
    with (
        pytest.raises(ValueError, match="boom"),
        Network(topo, log_dir=tmp_path / "logs"),
    ):
        raise ValueError("boom")
    netns_after = set(_list_netns())
    iface_after = set(_list_iface_names_root())
    assert h1 not in netns_after
    assert h2 not in netns_after
    assert netns_after - netns_before == set()
    # No leaked switch-side veth interfaces in root.
    assert sw_iface_1 not in iface_after
    assert sw_iface_2 not in iface_after
    # Host-side ifaces would have been in their own ns; if those ns's are
    # gone (asserted above) the kernel auto-removes them.
    assert iface_a not in iface_after
    assert iface_b not in iface_after
    assert iface_after - iface_before == set()


@pytest.mark.parametrize("service", ["gRPC", "Thrift"])
def test_port_collision_rolls_back_without_changing_original_network(
    tmp_path: Path, service: str
) -> None:
    suffix = _suffix()
    h1, h2, s1, s2 = f"h{suffix}a", f"h{suffix}b", f"s{suffix}a", f"s{suffix}b"
    grpc_port, thrift_port = _free_port(), _free_port()
    original = Topology()
    original.add_host(h1, ip="10.0.0.1/24")
    original.add_switch(s1, p4_src=_SIMPLE_ROUTING, grpc_port=grpc_port, thrift_port=thrift_port)
    original.add_link(h1, s1)
    compiler = P4Compiler(cache_dir=tmp_path / "compiler-cache")
    with Network(original, compiler=compiler, log_dir=tmp_path / "original") as net:
        client = net.switch(s1).client
        client.insert_table_entry(
            "MyIngress.ipv4_lpm",
            {"hdr.ipv4.dstAddr": "10.0.1.0/24"},
            "MyIngress.set_egress_port",
            {"port": 1},
        )
        entries = client.list_table_entries()
        namespaces = set(_list_netns())
        interfaces = set(_list_iface_names_root())
        conflicting = Topology()
        conflicting.add_host(h2, ip="10.0.0.2/24")
        conflicting.add_switch(
            s2,
            p4_src=_SIMPLE_ROUTING,
            grpc_port=grpc_port if service == "gRPC" else _free_port(),
            thrift_port=thrift_port if service == "Thrift" else _free_port(),
        )
        conflicting.add_link(h2, s2)
        failed = Network(conflicting, compiler=compiler, log_dir=tmp_path / "conflicting")
        try:
            with pytest.raises(BMv2StartupError, match=f"{service}.*another process|returncode"):
                failed.start()
            assert not failed.is_running
            assert not failed.hosts and not failed.switches
            assert set(_list_netns()) == namespaces
            assert set(_list_iface_names_root()) == interfaces
            assert net.is_running
            assert net.host(h1).ping("127.0.0.1")
            assert client.list_table_entries() == entries
            client.delete_table_entry("MyIngress.ipv4_lpm", {"hdr.ipv4.dstAddr": "10.0.1.0/24"})
            assert client.list_table_entries() == []
        finally:
            failed.stop()
