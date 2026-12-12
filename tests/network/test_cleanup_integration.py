"""Signal cleanup in fresh processes with real Linux namespaces."""

from __future__ import annotations

import contextlib
import os
import select
import signal
import socket
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration

_SCRIPT = """
import asyncio
import signal
import sys

from p4net import Network
from p4net.network import _cleanup as cleanup
from p4net.runtime import NetworkNamespace
from p4net.topo import Topology

name, mode = sys.argv[1:]
signal.signal(signal.SIGHUP, signal.SIG_DFL)

async def main():
    topo = Topology()
    topo.add_host(name, ip="10.247.0.1/24",
                  ip6="fd00:38::1/64" if mode == "starting-ipv6" else None)
    if mode == "starting-ipv6":
        topo.add_host(name + "a", ip6="fd00:38::2/64")
        topo.add_link(name, name + "a")
    net = Network(topo)
    if mode.startswith("starting-"):
        def pause():
            print("ready", flush=True)
            assert sys.stdin.readline() == "release\\n"

        if mode == "starting-ipv6":
            execute = NetworkNamespace.exec
            paused = False
            def execute_paused(self, argv, **kwargs):
                nonlocal paused
                if argv == ["ip", "-j", "-6", "addr", "show"] and not paused:
                    paused = True
                    pause()
                return execute(self, argv, **kwargs)
            NetworkNamespace.exec = execute_paused
        elif mode == "starting-namespace":
            create = NetworkNamespace.create
            def create_paused(self):
                create(self)
                pause()
            NetworkNamespace.create = create_paused
        else:
            validate = topo.validate
            def validate_paused():
                validate()
                pause()
            topo.validate = validate_paused

        finish_stop = net._finish_stop
        def finish_stop_announced(future):
            print("stopping", flush=True)
            finish_stop(future)
        net._finish_stop = finish_stop_announced
        await net.astart()
        raise AssertionError("startup completed despite shutdown")

    if mode == "astart":
        await net.astart()
    else:
        if mode == "main-first":
            cleanup.install_handlers()
        await asyncio.to_thread(net.start)
        if mode == "worker-first":
            cleanup.install_handlers()
    print("ready", flush=True)
    await asyncio.Event().wait()

asyncio.run(main())
"""

_SYNC_SCRIPT = """
import signal
import sys
from pathlib import Path
from unittest.mock import patch

from p4net import Network
from p4net.runtime import BMv2Switch, NetworkNamespace, VethPair
from p4net.topo import Topology

name, resource, signum, pid_file = sys.argv[1:]
signum = int(signum)
signal.signal(signum, signal.SIG_DFL)

topo = Topology()
if resource == "namespace":
    topo.add_host(name)
    resource_type, method = NetworkNamespace, "create"
else:
    topo.add_switch(name)
    if resource == "veth":
        topo.add_switch(name + "a")
        topo.add_link(name, name + "a")
        resource_type, method = VethPair, "create"
    else:
        resource_type, method = BMv2Switch, "start"

create = getattr(resource_type, method)

def interrupt_after_create(self, *args, **kwargs):
    create(self, *args, **kwargs)
    if resource == "bmv2":
        Path(pid_file).write_text(str(self.pid))
    print("created", flush=True)
    signal.raise_signal(signum)

with patch.object(resource_type, method, interrupt_after_create):
    with Network(topo, external_controller=True):
        raise AssertionError("startup completed despite shutdown")
"""


@pytest.mark.parametrize(
    "resource",
    ["namespace", "veth", pytest.param("bmv2", marks=pytest.mark.requires_bmv2)],
)
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_signal_cleans_up_resource_during_sync_start(
    resource: str, signum: signal.Signals, tmp_path: Path
) -> None:
    name = "h" + uuid.uuid4().hex[:6]
    namespace = Path("/var/run/netns") / name
    interfaces = {f"{name}-eth1", f"{name}a-eth1"}
    pid_file = tmp_path / "switch.pid"
    assert not namespace.exists()
    assert interfaces.isdisjoint(iface for _, iface in socket.if_nameindex())
    try:
        result = subprocess.run(
            [sys.executable, "-c", _SYNC_SCRIPT, name, resource, str(signum.value), str(pid_file)],
            capture_output=True,
            text=True,
            timeout=15,
            start_new_session=True,
        )
        assert result.returncode == -signum, (result.returncode, result.stdout, result.stderr)
        assert result.stdout == "created\n"
        assert not namespace.exists(), f"namespace {name} survived {signum.name}"
        assert interfaces.isdisjoint(iface for _, iface in socket.if_nameindex())
        if resource == "bmv2":
            assert not (Path("/proc") / pid_file.read_text()).exists()
    finally:
        if namespace.exists():
            subprocess.run(["ip", "netns", "delete", name], check=True, capture_output=True)
        for iface in interfaces.intersection(iface for _, iface in socket.if_nameindex()):
            # Deleting either end removes the pair.
            subprocess.run(["ip", "link", "delete", iface], check=True, capture_output=True)
            break
        if pid_file.exists():
            pid = int(pid_file.read_text())
            with contextlib.suppress(FileNotFoundError, ProcessLookupError):
                if Path(os.readlink(f"/proc/{pid}/exe")).name == "simple_switch_grpc":
                    os.kill(pid, signal.SIGKILL)


@pytest.mark.parametrize(
    "mode",
    [
        "worker-first",
        "main-first",
        "astart",
        "starting-validate",
        "starting-namespace",
        "starting-ipv6",
    ],
)
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_signal_waits_for_namespace_cleanup(mode: str, signum: signal.Signals) -> None:
    name = "h" + uuid.uuid4().hex[:6]
    namespace = Path("/var/run/netns") / name
    assert not namespace.exists()
    proc = subprocess.Popen(
        [sys.executable, "-c", _SCRIPT, name, mode],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        assert proc.stdout is not None
        assert select.select([proc.stdout], [], [], 15)[0], "network did not become ready"
        line = proc.stdout.readline()
        if line != "ready\n":
            output, errors = proc.communicate(timeout=5)
            pytest.fail(line + output + errors)
        assert namespace.exists() == (mode != "starting-validate")
        proc.send_signal(signum)
        if mode.startswith("starting-"):
            assert select.select([proc.stdout], [], [], 5)[0], "shutdown did not start"
            assert proc.stdout.readline() == "stopping\n"
            assert namespace.exists() == (mode != "starting-validate")
            assert proc.stdin is not None
            proc.stdin.write("release\n")
            proc.stdin.flush()
        output, errors = proc.communicate(timeout=15)
        assert proc.returncode == -signum, (proc.returncode, output, errors)
        assert not namespace.exists(), f"namespace {name} survived {signum.name}"
        if mode == "starting-ipv6":
            assert not (namespace.parent / (name + "a")).exists()
    finally:
        if proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate(timeout=5)
        if namespace.exists():
            subprocess.run(["ip", "netns", "delete", name], check=True, capture_output=True)
