"""Readiness checks against real TCP listeners and child processes."""

from __future__ import annotations

import asyncio
import errno
import json
import socket
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from p4net.runtime import BMv2StartupError, BMv2Switch

_SERVER = """\
import socket
import sys
import time
from pathlib import Path

if '--help' in sys.argv:
    print('--thrift-port arg')
    sys.exit(0)
grpc = sys.argv[sys.argv.index('--grpc-server-addr') + 1]
thrift = int(sys.argv[sys.argv.index('--thrift-port') + 1])
mode = Path(sys.argv[sys.argv.index('--') - 1])
listeners = []
for service, host, port in [('grpc', *grpc.rsplit(':', 1)), ('thrift', '0.0.0.0', thrift)]:
    if mode.name not in ('both', 'shared', service):
        continue
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if mode.name == 'shared':
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.bind((host, int(port)))
    sock.listen()
    listeners.append(sock)
Path(str(mode) + '.ready').touch()
time.sleep(30)
"""


@contextmanager
def _other_address_listener(host: str, family: int = socket.AF_INET) -> Iterator[socket.socket]:
    with ExitStack() as cleanup:
        while True:
            reserved = cleanup.enter_context(socket.socket())
            reserved.bind(("127.0.0.1", 0))
            port = int(reserved.getsockname()[1])
            holder = cleanup.enter_context(socket.socket(family))
            if family == socket.AF_INET6:
                holder.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            try:
                holder.bind((host, port))
            except OSError as exc:
                if exc.errno == errno.EADDRINUSE:
                    continue
                raise
            holder.listen()
            reserved.close()
            yield holder
            return


@pytest.fixture
def python_switch(tmp_path: Path) -> Iterator[Callable[..., BMv2Switch]]:
    binary = tmp_path / "tcp-server"
    binary.write_text(f"#!{sys.executable}\n{_SERVER}")
    binary.chmod(0o755)
    switches: list[BMv2Switch] = []

    def make_switch(
        *,
        mode: str = "both",
        grpc_port: int | None = None,
        grpc_bind_addr: str = "127.0.0.1",
    ) -> BMv2Switch:
        if grpc_port is None:
            with socket.socket() as holder:
                holder.bind((grpc_bind_addr, 0))
                grpc_port = int(holder.getsockname()[1])
        sw = BMv2Switch(
            f"s{len(switches)}",
            device_id=0,
            grpc_port=grpc_port,
            bmv2_json=tmp_path / mode,
            port_to_iface={},
            log_dir=tmp_path,
            grpc_bind_addr=grpc_bind_addr,
            binary=str(binary),
        )
        switches.append(sw)
        sw.start()
        return sw

    yield make_switch
    for sw in switches:
        sw.stop()


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
def test_readiness_rejects_foreign_listener(
    python_switch: Callable[..., BMv2Switch], host: str
) -> None:
    with socket.create_server((host, 0)) as holder:
        port = int(holder.getsockname()[1])
        sw = python_switch(mode="none", grpc_port=port)
        with pytest.raises(BMv2StartupError, match=r"gRPC.*another process"):
            sw.wait_until_ready(timeout=0.5)
        assert holder.getsockname()[1] == port


def test_grpc_alone_is_ready(python_switch: Callable[..., BMv2Switch]) -> None:
    with socket.create_server(("0.0.0.0", 0)):
        sw = python_switch(mode="grpc")
        sw.wait_until_ready(timeout=3)
        # Another process's wildcard listener is never a CLI endpoint.
        assert sw.thrift_port is None


@pytest.mark.parametrize("mode", ["none", "thrift"])
def test_timeout_preserves_live_child_diagnostics_before_cleanup(
    python_switch: Callable[..., BMv2Switch], tmp_path: Path, mode: str
) -> None:
    sw = python_switch(mode=mode)
    ready = tmp_path / f"{mode}.ready"
    deadline = time.monotonic() + 3.0
    while not ready.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ready.exists(), sw.log_file.read_text()

    with pytest.raises(BMv2StartupError, match="port within") as caught:
        sw.wait_until_ready(timeout=0.5)
    (path,) = tmp_path.glob(f"{sw.name}.startup-*.json")
    assert str(path) in str(caught.value)
    record = json.loads(path.read_text())
    assert record["pid"] == sw.pid
    assert record["returncode"] is None
    assert record["timeout_seconds"] == 0.5
    assert record["completed_polls"] > 0
    sample = record["last_observation"]
    assert sample["grpc_socket_inodes"] == []
    assert "thrift_socket_inodes" not in sample
    assert str(sw.pid) in record["process"]["stat"]
    assert str(sw.pid) in record["threads"]
    assert record["process"]["status"]
    assert record["process"]["wchan"]
    assert sw.is_running()
    sw.stop()
    assert json.loads(path.read_text()) == record


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0", "localhost"])
def test_readiness_accepts_owned_listeners(
    python_switch: Callable[..., BMv2Switch], host: str
) -> None:
    sw = python_switch(grpc_bind_addr=host)
    sw.wait_until_ready(timeout=3.0)

    with patch.object(sw, "_socket_inodes", side_effect=PermissionError):
        assert sw.thrift_port is None
    assert sw.thrift_port is not None
    grpc_host = "127.0.0.1" if host == "0.0.0.0" else host
    with (
        socket.create_connection((grpc_host, sw.grpc_port), timeout=3.0),
        socket.create_connection(("127.0.0.1", sw.thrift_port), timeout=3.0),
    ):
        assert sw.is_running()


def test_readiness_rejects_shared_grpc_listener(
    python_switch: Callable[..., BMv2Switch], tmp_path: Path
) -> None:
    with socket.socket() as holder:
        holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        holder.bind(("127.0.0.1", 0))
        holder.listen()
        port = int(holder.getsockname()[1])
        sw = python_switch(mode="shared", grpc_port=port)
        deadline = time.monotonic() + 3.0
        while not (tmp_path / "shared.ready").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert (tmp_path / "shared.ready").exists(), sw.log_file.read_text()
        with pytest.raises(BMv2StartupError, match=r"gRPC.*another process"):
            sw.wait_until_ready(timeout=0.5)


def test_readiness_ignores_other_ipv4_address(
    python_switch: Callable[..., BMv2Switch],
) -> None:
    with _other_address_listener("127.0.0.2") as holder:
        sw = python_switch(grpc_port=int(holder.getsockname()[1]))
        sw.wait_until_ready(timeout=3.0)


def test_readiness_ignores_ipv6_only_listener(
    python_switch: Callable[..., BMv2Switch],
) -> None:
    with _other_address_listener("::", socket.AF_INET6) as holder:
        sw = python_switch(grpc_port=int(holder.getsockname()[1]))
        sw.wait_until_ready(timeout=3.0)


def test_readiness_rejects_foreign_dual_stack_listener(
    python_switch: Callable[..., BMv2Switch],
) -> None:
    with socket.socket(socket.AF_INET6) as holder:
        holder.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        holder.bind(("::", 0))
        holder.listen()
        sw = python_switch(mode="none", grpc_port=int(holder.getsockname()[1]))
        with pytest.raises(BMv2StartupError, match=r"gRPC.*another process"):
            sw.wait_until_ready(timeout=0.5)


@pytest.mark.parametrize("family", [socket.AF_INET, socket.AF_INET6])
def test_ignored_address_port_is_selected_on_grpc_bind_address(
    python_switch: Callable[..., BMv2Switch], family: int
) -> None:
    real_socket = socket.socket
    with real_socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        occupied_port = int(occupied.getsockname()[1])
        other_host = "127.0.0.2" if family == socket.AF_INET else "::"

        class PreferOccupiedPort(real_socket):
            def bind(self, address: Any) -> None:
                if self.family == family and address == (other_host, 0):
                    super().bind((other_host, occupied_port))
                else:
                    super().bind(address)

        selected: list[BMv2Switch] = []

        def make_switch(**kwargs: Any) -> BMv2Switch:
            sw = python_switch(**kwargs)
            selected.append(sw)
            return sw

        with patch.object(socket, "socket", PreferOccupiedPort):
            if family == socket.AF_INET:
                test_readiness_ignores_other_ipv4_address(make_switch)
            else:
                test_readiness_ignores_ipv6_only_listener(make_switch)
        assert len(selected) == 1
        assert selected[0].grpc_port != occupied_port
        assert occupied.getsockname()[1] == occupied_port


async def test_cli_port_in_event_loop(python_switch: Callable[..., BMv2Switch]) -> None:
    sw = python_switch()
    await asyncio.to_thread(sw.wait_until_ready, timeout=3)
    assert sw.thrift_port is not None
