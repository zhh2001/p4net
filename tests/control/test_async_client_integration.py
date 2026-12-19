"""End-to-end tests for ``AsyncP4RuntimeClient`` against a real BMv2 stack.

Marked with ``integration + requires_p4c + requires_bmv2``. Each test is
``async def`` and runs under pytest-asyncio's ``auto`` mode.

Run with:

    sudo -E env "PATH=$PATH" pytest \\
      --run-integration --run-p4c --run-bmv2 \\
      -m "integration and requires_p4c and requires_bmv2" \\
      tests/control/test_async_client_integration.py
"""

from __future__ import annotations

import asyncio
import signal
import socket
import threading
import uuid
from collections.abc import AsyncIterator, Coroutine
from concurrent.futures import CancelledError as FutureCancelledError
from concurrent.futures import Future
from contextlib import ExitStack
from inspect import CORO_CLOSED, getcoroutinestate
from pathlib import Path
from runpy import run_path
from typing import Any

import grpc
import pytest
from google.rpc import code_pb2
from p4.v1 import p4runtime_pb2
from pytest_mock import MockerFixture

from p4net import Network
from p4net.compiler import P4Compiler
from p4net.control import (
    AsyncOperationCancelledError,  # noqa: F401  (exposed for tests if useful)
    AsyncP4RuntimeClient,
    ConnectionError,
    DuplicateEntryError,
    EntryNotFoundError,
    NoSuchRegisterError,
    NotPrimaryError,
    P4InfoIndex,
    P4RuntimeError,
)
from p4net.network import NetworkError, NetworkNotRunningError, RunningSwitch, _cleanup
from p4net.runtime import BMv2Switch
from p4net.topo import Topology

pytestmark = [
    pytest.mark.integration,
    pytest.mark.requires_p4c,
    pytest.mark.requires_bmv2,
]

_FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "p4"
_SIMPLE_ROUTING = _FIXTURES / "simple_routing.p4"
_REGISTER_DEMO = _FIXTURES / "register_demo.p4"


def _suffix() -> str:
    return uuid.uuid4().hex[:6]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_async_concurrent_example_connects_all_hosts(tmp_path: Path) -> None:
    example_file = Path(__file__).resolve().parents[2] / "examples/async_concurrent/topology.py"
    example = run_path(str(example_file))
    data = example["topology"].to_dict()
    with ExitStack() as ports:
        for switch in data["switches"].values():
            for field in ("grpc_port", "thrift_port"):
                listener = ports.enter_context(socket.socket())
                listener.bind(("127.0.0.1", 0))
                switch[field] = listener.getsockname()[1]

    with Network(
        Topology.from_dict(data),
        compiler=P4Compiler(cache_dir=tmp_path / "compiler"),
        log_dir=tmp_path / "logs",
    ) as net:
        example["setup"](net)
        results = net.pingall(timeout=1)
        assert len(results) == 6 and all(results.values()), results


# ---------------------------------------------------------------------------
# 1. Basic lifecycle on a single switch.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("entry", ["astart", "worker"])
async def test_basic_lifecycle(tmp_path: Path, entry: str) -> None:
    suffix = _suffix()
    s = f"s{suffix}"
    h = f"h{suffix}"
    topo = Topology()
    topo.add_host(h, ip="10.0.0.1/24")
    topo.add_switch(s, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(h, s, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    if entry == "astart":
        await net.astart()
    else:
        await asyncio.to_thread(net.start)
    try:
        sw = net.switch(s)
        client = sw.async_client
        # Async client takes secondary (sync client owns primary at ts=startup ms).
        # Use election_id=(0,0) explicitly so we don't trip the not-primary check.
        client._election_id = (0, 0)
        await client.connect()
        assert client.is_connected
        assert not client.is_primary
        # Reads work; writes are rejected for secondary clients (see test below).
        seen: list[dict] = []
        async for e in client.list_table_entries("MyIngress.ipv4_lpm"):
            seen.append(e)
        # No entries yet — the sync client hasn't programmed anything.
        assert seen == []
        await client.disconnect()
        assert not client.is_connected
    finally:
        await net.astop()


async def test_cancelled_async_disconnect_preserves_channel_close_failure(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    suffix = _suffix()
    switch, host = f"s{suffix}", f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(switch, _SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await net.astart()
    client = net.switch(switch).async_client
    client._election_id = (0, 0)
    closing, release = asyncio.Event(), asyncio.Event()
    failure = OSError("gRPC close failed during cancellation")
    cancellation = None
    disconnect = None

    async def observe_disconnect() -> None:
        nonlocal cancellation
        try:
            await client.disconnect()
        except asyncio.CancelledError as exc:
            cancellation = exc
            raise

    try:
        await client.connect()
        owner = asyncio.get_running_loop()
        channel = client._channel
        close = channel.close

        async def fail_once() -> None:
            if attempt.await_count == 1:
                closing.set()
                await release.wait()
                raise failure
            await close()

        attempt = mocker.patch.object(channel, "close", side_effect=fail_once)
        disconnect = asyncio.create_task(observe_disconnect())
        await asyncio.wait_for(closing.wait(), timeout=2)
        for message in ("cancel disconnect", "cancel again"):
            assert disconnect.cancel(message)
            await asyncio.sleep(0)
            assert not disconnect.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(disconnect, timeout=3)
        assert cancellation is not None and cancellation.args == ("cancel disconnect",)
        assert isinstance(cancellation.__cause__, ConnectionError)
        assert cancellation.__cause__.__cause__ is failure
        assert client._channel is channel and client._owning_loop is owner
        assert channel.get_state() != grpc.ChannelConnectivity.SHUTDOWN
        assert not client.is_connected and net.is_running

        await client.disconnect()
        assert attempt.await_count == 2 and client._channel is None
        assert client._owning_loop is None
        assert channel.get_state() == grpc.ChannelConnectivity.SHUTDOWN
    finally:
        release.set()
        if disconnect is not None:
            await asyncio.gather(disconnect, return_exceptions=True)
        await net.astop()


async def test_cancelled_astart_cleans_up_real_switch_and_links(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    suffix = _suffix()
    switch, host = f"s{suffix}", f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(
        switch, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port()
    )
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    loop = asyncio.get_running_loop()
    ready = asyncio.Event()
    release = threading.Event()
    wait_until_ready = BMv2Switch.wait_until_ready
    switches: list[BMv2Switch] = []

    def pause_after_ready(self: BMv2Switch, *args: Any, **kwargs: Any) -> None:
        wait_until_ready(self, *args, **kwargs)
        switches.append(self)
        loop.call_soon_threadsafe(ready.set)
        assert release.wait(timeout=5), "startup was not released"

    mocker.patch.object(BMv2Switch, "wait_until_ready", pause_after_ready)
    startup = asyncio.create_task(net.astart())
    try:
        await asyncio.wait_for(ready.wait(), timeout=10)
        namespaces = list(net._namespaces.values())
        veths = list(net._veth_pairs)
        assert namespaces and veths and switches
        startup.cancel()
        await asyncio.sleep(0)
        assert not startup.done()
        assert all(ns.exists for ns in namespaces)
        assert all(sw.is_running() for sw in switches)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(startup, timeout=10)
        assert not net.is_running
        assert all(not ns.exists for ns in namespaces)
        assert all(not sw.is_running() for sw in switches)
        assert not net._veth_pairs
        assert not net._clients
        await net.astart()
        assert net.is_running
    finally:
        release.set()
        await asyncio.gather(startup, return_exceptions=True)
        await net.astop()


@pytest.mark.parametrize("cancel_again", [False, True])
async def test_cancelled_astart_preserves_a_shutdown_error(
    tmp_path: Path, mocker: MockerFixture, cancel_again: bool
) -> None:
    suffix = _suffix()
    switch, host = f"s{suffix}", f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(switch, _SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    loop = asyncio.get_running_loop()
    ready, closing = asyncio.Event(), asyncio.Event()
    resume_startup, resume_close = threading.Event(), threading.Event()
    start = net._do_start
    failure = OSError("could not close channel during startup rollback")
    cancellation = None

    def pause_startup() -> None:
        start()
        loop.call_soon_threadsafe(ready.set)
        assert resume_startup.wait(timeout=5)

    async def observe_startup() -> None:
        nonlocal cancellation
        try:
            await net.astart()
        except asyncio.CancelledError as exc:
            cancellation = exc
            raise

    mocker.patch.object(net, "_do_start", side_effect=pause_startup)
    startup = asyncio.create_task(observe_startup())
    try:
        await asyncio.wait_for(ready.wait(), timeout=10)
        client = net._clients[switch]
        channel = client._channel
        close = channel.close
        namespaces = tuple(net._namespaces.values())
        bmv2 = net._bmv2_switches[switch]

        def fail_once() -> None:
            if attempt.call_count == 1:
                loop.call_soon_threadsafe(closing.set)
                assert resume_close.wait(timeout=5)
                raise failure
            close()

        attempt = mocker.patch.object(channel, "close", side_effect=fail_once)
        assert startup.cancel("cancel startup")
        await asyncio.sleep(0)
        assert not startup.done()
        resume_startup.set()
        await asyncio.wait_for(closing.wait(), timeout=3)
        if cancel_again:
            assert startup.cancel("cancel during rollback")
            await asyncio.sleep(0)
            assert not startup.done()
        resume_close.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(startup, timeout=4)
        assert cancellation is not None and cancellation.args == ("cancel startup",)
        error = cancellation.__cause__
        assert isinstance(error, NetworkError)
        assert isinstance(error.__cause__, ConnectionError)
        assert error.__cause__.__cause__ is failure
        assert not net.is_running and not bmv2.is_running()
        assert namespaces and not any(ns.exists for ns in namespaces)
        assert not net._veth_pairs
        assert client._channel is channel and net in _cleanup._ACTIVE

        await net.astop()
        assert attempt.call_count == 2 and client._channel is None
        assert net not in _cleanup._ACTIVE
    finally:
        resume_startup.set()
        resume_close.set()
        await asyncio.gather(startup, return_exceptions=True)
        await net.astop()


@pytest.mark.parametrize("mode", ["async", "worker", "owner"])
async def test_network_stop_closes_async_connection(
    tmp_path: Path, mocker: MockerFixture, mode: str
) -> None:
    suffix = _suffix()
    switch = f"s{suffix}"
    host = f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(
        switch, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port()
    )
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await asyncio.to_thread(net.start)
    sw = net.switch(switch)
    client = sw.async_client
    client._election_id = (0, 0)
    try:
        await client.connect()
        owner = asyncio.get_running_loop()
        channel = client._channel
        stream_task = client._stream_task
        close = channel.close
        retire = client._retire
        closed_on: list[asyncio.AbstractEventLoop] = []

        async def close_on_owner() -> None:
            closed_on.append(asyncio.get_running_loop())
            await close()

        def fail_if_retired_again() -> asyncio.AbstractEventLoop | None:
            if retire_spy.call_count == 2:
                raise OSError("status check attempted a second retirement")
            return retire()

        mocker.patch.object(channel, "close", side_effect=close_on_owner)
        retire_spy = mocker.patch.object(client, "_retire", side_effect=fail_if_retired_again)
        if mode == "worker":
            await asyncio.to_thread(net.stop)
        elif mode == "owner":
            net.stop()
            await net.astop()
        else:
            await net.astop()
        assert closed_on == [owner]
        assert channel.get_state() == grpc.ChannelConnectivity.SHUTDOWN
        assert stream_task is not None and stream_task.done()
        assert client._channel is None
        assert client._stream_task is None
        assert client._loop is None
        assert not client.is_connected
        assert not client.is_primary
        assert sw._async_client is None
        assert not sw.bmv2.is_running()
        assert not net.is_running
        await net.astop()
        retire_spy.assert_called_once_with()
    finally:
        await client.disconnect()
        await asyncio.to_thread(net.stop)


@pytest.mark.parametrize("channel_closed_before_retry", [False, True])
async def test_shutdown_continues_after_async_client_retirement_fails(
    tmp_path: Path, mocker: MockerFixture, channel_closed_before_retry: bool
) -> None:
    suffix = _suffix()
    switch, peer, hostname = f"s{suffix}a", f"s{suffix}b", f"h{suffix}"
    topo = Topology()
    topo.add_host(hostname, ip="10.0.0.1/24")
    for name in (switch, peer):
        topo.add_switch(name, _SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(hostname, switch, port_b=1)
    topo.add_link(switch, peer, port_a=2, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await net.astart()
    failing_switch, peer_switch = net.switch(switch), net.switch(peer)
    client, peer_client = failing_switch.async_client, peer_switch.async_client
    client._election_id = peer_client._election_id = (0, 0)
    namespace = net.host(hostname).namespace
    owner = asyncio.get_running_loop()
    retried = asyncio.Event()
    failure = OSError("async client retirement failed")
    retire = client._retire
    retry = None

    def fail_once() -> asyncio.AbstractEventLoop | None:
        if attempt.call_count == 1:
            raise failure
        loop = retire()
        owner.call_soon_threadsafe(retried.set)
        return loop

    try:
        await client.connect()
        await peer_client.connect()
        channel = client._channel
        attempt = mocker.patch.object(client, "_retire", side_effect=fail_once)
        # Keep the failed client's reader from closing its channel after BMv2 exits.
        async with client._teardown_lock:
            with pytest.raises(
                NetworkError, match=f"could not close gRPC channel for '{switch}'"
            ) as raised:
                await net.astop()
            assert isinstance(raised.value.__cause__, ConnectionError)
            assert raised.value.__cause__.__cause__ is failure
            attempt.assert_called_once_with()
            assert peer_client._channel is None and peer_switch.client._has_channel is False
            assert not net.is_running and not net.switches and not net._veth_pairs
            assert not namespace.exists
            assert not failing_switch.bmv2.is_running() and not peer_switch.bmv2.is_running()
            assert client._channel is channel and net in _cleanup._ACTIVE
            assert failing_switch._async_client is client
            with pytest.raises(NetworkNotRunningError):
                _ = failing_switch.async_client

            if not channel_closed_before_retry:
                retry = asyncio.create_task(net.astop())
                await asyncio.wait_for(retried.wait(), timeout=3)

        if channel_closed_before_retry:
            await client.disconnect()
            assert client._channel is None and not client._retired
            with pytest.raises(NetworkError, match="Network shutdown is still running"):
                await net.astart()
            await net.astop()
        else:
            assert retry is not None
            await asyncio.wait_for(retry, timeout=3)
        assert client._retired and failing_switch._async_client is None
        assert channel.get_state() == grpc.ChannelConnectivity.SHUTDOWN
        assert client._channel is None and net not in _cleanup._ACTIVE
    finally:
        if retry is not None:
            await asyncio.gather(retry, return_exceptions=True)
        await net.astop()


@pytest.mark.parametrize("cancel_waiter", [False, True])
async def test_network_shutdown_reports_and_retries_channel_close_failure(
    tmp_path: Path, mocker: MockerFixture, cancel_waiter: bool
) -> None:
    suffix = _suffix()
    switch, host = f"s{suffix}", f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(
        switch, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port()
    )
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await net.astart()
    sw = net.switch(switch)
    client = sw.async_client
    client._election_id = (0, 0)
    channel = None
    original_close = None
    closing, release = asyncio.Event(), asyncio.Event()
    waiters = []
    cancellation = None

    async def observe_cancelled_shutdown() -> None:
        nonlocal cancellation
        try:
            await net.astop()
        except asyncio.CancelledError as exc:
            cancellation = exc
            raise

    try:
        await client.connect()
        owner = asyncio.get_running_loop()
        channel = client._channel
        original_close = channel.close
        failure = RuntimeError("gRPC close failed")
        close_calls = 0

        async def close_once_failed() -> None:
            nonlocal close_calls
            close_calls += 1
            assert asyncio.get_running_loop() is owner
            if close_calls == 1:
                closing.set()
                await release.wait()
                raise failure
            await original_close()

        mocker.patch.object(channel, "close", side_effect=close_once_failed)
        shutdown = asyncio.create_task(net.astop())
        waiters.append(shutdown)
        await asyncio.wait_for(closing.wait(), timeout=2)
        if cancel_waiter:
            cancelled_shutdown = asyncio.create_task(observe_cancelled_shutdown())
            waiters.append(cancelled_shutdown)
            await asyncio.sleep(0)
            assert cancelled_shutdown.cancel("shutdown waiter cancelled")
            await asyncio.sleep(0)
            assert not cancelled_shutdown.done()
        release.set()
        _, pending = await asyncio.wait(waiters, timeout=3)
        assert not pending
        with pytest.raises(
            NetworkError, match=f"could not close gRPC channel for '{switch}'"
        ) as raised:
            await shutdown
        assert isinstance(raised.value.__cause__, ConnectionError)
        assert raised.value.__cause__.__cause__ is failure
        if cancel_waiter:
            with pytest.raises(asyncio.CancelledError):
                await cancelled_shutdown
            assert cancellation is not None and cancellation.args == ("shutdown waiter cancelled",)
            assert cancellation.__cause__ is raised.value
            assert cancelled_shutdown.cancelled()
        assert not net.is_running and not sw.bmv2.is_running()
        assert client._channel is channel
        assert channel.get_state() != grpc.ChannelConnectivity.SHUTDOWN
        with pytest.raises(NetworkError, match="Network shutdown is still running"):
            await net.astart()

        redeliver = mocker.patch.object(_cleanup, "_redeliver")
        await _cleanup._cleanup_before_signal(signal.SIGTERM)
        redeliver.assert_called_once_with(signal.SIGTERM)
        assert channel.get_state() == grpc.ChannelConnectivity.SHUTDOWN
        assert close_calls == 2
        assert client._channel is None and client._loop is None
        assert net not in _cleanup._ACTIVE
    finally:
        release.set()
        await asyncio.gather(*waiters, return_exceptions=True)
        try:
            await net.astop()
        finally:
            if channel is not None and original_close is not None:
                await original_close()


@pytest.mark.parametrize("failure_stage", ["schedule", "disconnect", "timeout"])
async def test_network_shutdown_reports_and_retries_async_disconnect_errors(
    tmp_path: Path, mocker: MockerFixture, failure_stage: str
) -> None:
    suffix = _suffix()
    switch, host = f"s{suffix}", f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(switch, _SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await net.astart()
    sw = net.switch(switch)
    client = sw.async_client
    client._election_id = (0, 0)
    disconnect = client.disconnect
    retry = None
    try:
        await client.connect()
        channel = client._channel
        owner = asyncio.get_running_loop()
        schedule = asyncio.run_coroutine_threadsafe
        failure_type = TimeoutError if failure_stage == "timeout" else OSError
        failure = failure_type("async disconnect failed")
        attempts: list[Coroutine[Any, Any, None]] = []
        retry_scheduled = asyncio.Event()

        async def fail_during_disconnect() -> None:
            assert asyncio.get_running_loop() is owner
            if len(attempts) == 1:
                raise failure
            await disconnect()

        def fail_once(
            coroutine: Coroutine[Any, Any, None], loop: asyncio.AbstractEventLoop
        ) -> Future[None]:
            assert loop is owner and loop.is_running()
            attempts.append(coroutine)
            if len(attempts) == 1 and failure_stage == "schedule":
                raise failure
            result = schedule(coroutine, loop)
            if len(attempts) > 1:
                loop.call_soon_threadsafe(retry_scheduled.set)
            return result

        if failure_stage != "schedule":
            mocker.patch.object(client, "disconnect", side_effect=fail_during_disconnect)
        mocker.patch.object(asyncio, "run_coroutine_threadsafe", side_effect=fail_once)
        # Keep the reader from closing the channel after BMv2 exits.
        async with client._teardown_lock:
            with pytest.raises(
                NetworkError, match=f"could not close gRPC channel for '{switch}'"
            ) as raised:
                await net.astop()
            assert isinstance(raised.value.__cause__, ConnectionError)
            cause = raised.value.__cause__.__cause__
            if failure_stage == "timeout":
                assert isinstance(cause, TimeoutError) and cause.args == failure.args
            else:
                assert cause is failure
            (first_attempt,) = attempts
            assert getcoroutinestate(first_attempt) == CORO_CLOSED
            assert client._channel is channel
            assert channel.get_state() != grpc.ChannelConnectivity.SHUTDOWN
            assert not net.is_running and not sw.bmv2.is_running()
            (pending,) = net._async_disconnects
            assert pending.client is client and pending.future is None
            assert net in _cleanup._ACTIVE

            retry = asyncio.create_task(net.astop())
            await asyncio.wait_for(retry_scheduled.wait(), timeout=3)
        await asyncio.wait_for(retry, timeout=3)
        assert len(attempts) == 2 and attempts[1] is not first_attempt
        assert channel.get_state() == grpc.ChannelConnectivity.SHUTDOWN
        assert client._channel is None and client._loop is None
        assert not net._async_disconnects and net not in _cleanup._ACTIVE
    finally:
        if retry is not None:
            await asyncio.gather(retry, return_exceptions=True)
        try:
            await disconnect()
        finally:
            await net.astop()


@pytest.mark.parametrize("phase", ["before_close", "close_succeeds", "close_fails"])
async def test_network_shutdown_handles_cancelled_async_disconnect(
    tmp_path: Path, mocker: MockerFixture, phase: str
) -> None:
    suffix = _suffix()
    switch, host = f"s{suffix}", f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(switch, _SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await net.astart()
    sw = net.switch(switch)
    client = sw.async_client
    client._election_id = (0, 0)
    disconnect = client.disconnect
    closing, release = asyncio.Event(), asyncio.Event()
    scheduled = asyncio.get_running_loop().create_future()
    tasks = []
    before_close = phase == "before_close"
    try:
        await client.connect()
        channel = client._channel
        close = channel.close
        failure = RuntimeError("concurrent gRPC close failed")

        async def close_after_release() -> None:
            closing.set()
            await release.wait()
            if phase != "close_succeeds" and close_spy.await_count == 1:
                raise failure
            await close()

        async def track_disconnect() -> None:
            if not scheduled.done():
                scheduled.set_result(asyncio.current_task())
            await disconnect()

        close_spy = mocker.patch.object(channel, "close", side_effect=close_after_release)
        if before_close:
            concurrent_close = asyncio.create_task(disconnect())
            tasks.append(concurrent_close)
            await asyncio.wait_for(closing.wait(), timeout=2)

        disconnect_spy = mocker.patch.object(client, "disconnect", side_effect=track_disconnect)
        shutdown = asyncio.create_task(net.astop())
        tasks.append(shutdown)
        network_disconnect = await asyncio.wait_for(scheduled, timeout=2)
        if not before_close:
            await asyncio.wait_for(closing.wait(), timeout=2)
        assert network_disconnect.cancel("cancel network disconnect")
        if not before_close:
            await asyncio.sleep(0)
            assert not shutdown.done()
            release.set()

        if phase == "close_succeeds":
            await asyncio.wait_for(shutdown, timeout=3)
            disconnect_spy.assert_awaited_once()
        else:
            with pytest.raises(
                NetworkError, match=f"could not close gRPC channel for '{switch}'"
            ) as shutdown_error:
                await asyncio.wait_for(shutdown, timeout=3)
            error = shutdown_error.value.__cause__
            assert isinstance(error, ConnectionError)
            cause = error.__cause__
            if before_close:
                assert isinstance(cause, FutureCancelledError)
                release.set()
                with pytest.raises(ConnectionError) as concurrent_error:
                    await asyncio.wait_for(concurrent_close, timeout=3)
                assert concurrent_error.value.__cause__ is failure
            else:
                assert isinstance(cause, asyncio.CancelledError)
                assert cause.args == ("cancel network disconnect",)
                assert isinstance(cause.__cause__, ConnectionError)
                assert cause.__cause__.__cause__ is failure
            (pending,) = net._async_disconnects
            assert pending.client is client and pending.future is None
            assert net in _cleanup._ACTIVE
            assert client._channel is channel
            assert channel.get_state() != grpc.ChannelConnectivity.SHUTDOWN
            await asyncio.wait_for(net.astop(), timeout=3)
            assert disconnect_spy.await_count == 2

        assert channel.get_state() == grpc.ChannelConnectivity.SHUTDOWN
        assert client._channel is None and client._loop is None
        assert not net.is_running and not sw.bmv2.is_running()
        assert not net._async_disconnects and net not in _cleanup._ACTIVE
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await disconnect()
        finally:
            await net.astop()


@pytest.mark.parametrize("close_through_network", [True, False])
def test_stop_retains_async_client_while_its_loop_is_paused(
    tmp_path: Path, mocker: MockerFixture, close_through_network: bool
) -> None:
    suffix = _suffix()
    switch, host = f"s{suffix}", f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(
        switch, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port()
    )
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    net.start()
    sw = net.switch(switch)
    client = sw.async_client
    client._election_id = (0, 0)
    owner = asyncio.new_event_loop()
    retirement = mocker.spy(client, "_retire")
    try:
        owner.run_until_complete(client.connect())
        channel = client._channel
        close = mocker.spy(channel, "close")
        for _ in range(2):
            with pytest.raises(NetworkError, match="async client shutdown did not finish"):
                net.stop()
            assert not sw.bmv2.is_running()
            assert channel.get_state() != grpc.ChannelConnectivity.SHUTDOWN
            close.assert_not_awaited()
        with pytest.raises(NetworkError, match="Network shutdown is still running"):
            net.start()

        if close_through_network:
            owner.run_until_complete(net.astop())
        else:
            owner.run_until_complete(client.disconnect())
        close.assert_awaited_once()
        assert channel.get_state() == grpc.ChannelConnectivity.SHUTDOWN
        net.start()
        assert net.switch(switch) is not sw
        assert not net._async_disconnects
        retirement.assert_called_once_with()
    finally:
        owner.run_until_complete(client.disconnect())
        owner.run_until_complete(net.astop())
        owner.close()


@pytest.mark.parametrize("after_timeout", ["retry", "complete", "fail"])
async def test_network_stop_timeout_blocks_restart_until_async_close_finishes(
    tmp_path: Path, mocker: MockerFixture, after_timeout: str
) -> None:
    suffix = _suffix()
    switch, host = f"s{suffix}", f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(
        switch, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port()
    )
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await net.astart()
    sw = net.switch(switch)
    client = sw.async_client
    client._election_id = (0, 0)
    closing, release = asyncio.Event(), asyncio.Event()
    waiters = []

    try:
        await client.connect()
        channel = client._channel
        close = channel.close
        failure = RuntimeError("gRPC close failed")

        async def pause_close() -> None:
            closing.set()
            await release.wait()
            if after_timeout == "fail" and close_spy.await_count == 1:
                raise failure
            await close()

        close_spy = mocker.patch.object(channel, "close", side_effect=pause_close)
        waiters.append(asyncio.create_task(asyncio.to_thread(net.stop)))
        await asyncio.wait_for(closing.wait(), timeout=2.0)
        waiters.append(asyncio.create_task(net.astop()))
        results = await asyncio.wait_for(
            asyncio.gather(*waiters, return_exceptions=True), timeout=8.0
        )
        for result in results:
            assert isinstance(result, NetworkError), results
            assert str(result) == "async client shutdown did not finish"
        assert channel.get_state() != grpc.ChannelConnectivity.SHUTDOWN
        assert not sw.bmv2.is_running()
        assert not net.is_running
        with pytest.raises(NetworkError, match="Network shutdown is still running"):
            await net.astart()
        with pytest.raises(NetworkError, match="Network shutdown is still running"):
            await asyncio.to_thread(net.start)
        assert not net.switches

        release.set()
        if after_timeout == "retry":
            await asyncio.wait_for(asyncio.to_thread(net.stop), timeout=3.0)
        else:
            (disconnect,) = net._async_disconnects
            assert disconnect.future is not None
            completion = asyncio.wrap_future(disconnect.future)
            if after_timeout == "fail":
                with pytest.raises(ConnectionError) as close_error:
                    await asyncio.wait_for(completion, timeout=3.0)
                assert close_error.value.__cause__ is failure
                assert channel.get_state() != grpc.ChannelConnectivity.SHUTDOWN
                with pytest.raises(NetworkError, match="Network shutdown is still running"):
                    await net.astart()
                with pytest.raises(NetworkError, match="Network shutdown is still running"):
                    await asyncio.to_thread(net.start)
                assert net._async_disconnects == [disconnect]
                assert net in _cleanup._ACTIVE

                with pytest.raises(
                    NetworkError, match=f"could not close gRPC channel for '{switch}'"
                ) as shutdown_error:
                    await net.astop()
                assert shutdown_error.value.__cause__ is close_error.value
                await net.astop()
            else:
                await asyncio.wait_for(completion, timeout=3.0)
        assert channel.get_state() == grpc.ChannelConnectivity.SHUTDOWN
        assert client._loop is None
        assert close_spy.await_count == (2 if after_timeout == "fail" else 1)

        await net.astart()
        assert net.switch(switch) is not sw
        assert not net._async_disconnects
    finally:
        release.set()
        await asyncio.gather(*waiters, return_exceptions=True)
        await client.disconnect()
        await net.astop()


async def test_network_astop_shares_timeout_across_async_channels(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    suffix = _suffix()
    topo = Topology()
    switch_names = [f"s{index}{suffix}" for index in (1, 2)]
    for index, switch in enumerate(switch_names, start=1):
        host = f"h{index}{suffix}"
        topo.add_host(host, ip=f"10.0.0.{index}/24")
        topo.add_switch(
            switch, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port()
        )
        topo.add_link(host, switch, port_b=1)

    net = Network(topo, log_dir=tmp_path / "logs")
    await net.astart()
    release = asyncio.Event()
    shutdown = None

    def hold_close(channel: grpc.aio.Channel) -> asyncio.Event:
        closing = asyncio.Event()
        close = channel.close

        async def close_after_release() -> None:
            closing.set()
            await release.wait()
            await close()

        mocker.patch.object(channel, "close", side_effect=close_after_release)
        return closing

    try:
        switches = [net.switch(name) for name in switch_names]
        channels = []
        closing = []
        for switch in switches:
            client = switch.async_client
            client._election_id = (0, 0)
            await client.connect()
            channel = client._channel
            assert channel is not None
            channels.append(channel)
            closing.append(hold_close(channel))

        shutdown = asyncio.create_task(net.astop())
        done, _ = await asyncio.wait([shutdown], timeout=8.0)
        assert shutdown in done, "async channel timeouts accumulated across switches"
        with pytest.raises(NetworkError, match="async client shutdown did not finish"):
            shutdown.result()
        assert all(event.is_set() for event in closing)
        assert all(channel.get_state() != grpc.ChannelConnectivity.SHUTDOWN for channel in channels)
        assert all(not switch.bmv2.is_running() for switch in switches)
        assert {close.switch for close in net._async_disconnects} == set(switch_names)

        release.set()
        await asyncio.wait_for(net.astop(), timeout=3.0)
        assert all(channel.get_state() == grpc.ChannelConnectivity.SHUTDOWN for channel in channels)
        assert not net._async_disconnects
    finally:
        release.set()
        if shutdown is not None:
            await asyncio.gather(shutdown, return_exceptions=True)
        await net.astop()


async def test_network_astop_during_async_connect(tmp_path: Path, mocker: MockerFixture) -> None:
    suffix = _suffix()
    switch = f"s{suffix}"
    host = f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(
        switch, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port()
    )
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await asyncio.to_thread(net.start)
    client = net.switch(switch).async_client
    started = asyncio.Event()

    async def hold_arbitration(_stream_call: Any) -> None:
        started.set()
        await asyncio.Event().wait()

    mocker.patch.object(client, "_stream_consumer", side_effect=hold_arbitration)
    connecting = asyncio.create_task(client.connect(timeout=30.0))
    try:
        await asyncio.wait_for(started.wait(), timeout=2.0)
        channel = client._channel
        stream_task = client._stream_task
        await net.astop()
        with pytest.raises(ConnectionError, match="closed"):
            await asyncio.wait_for(asyncio.shield(connecting), timeout=0.5)
        assert channel.get_state() == grpc.ChannelConnectivity.SHUTDOWN
        assert stream_task is not None and stream_task.done()
        assert client._channel is None
        assert not client.is_connected
        assert not net.is_running
    finally:
        connecting.cancel()
        await asyncio.gather(connecting, return_exceptions=True)
        await client.disconnect()
        await asyncio.to_thread(net.stop)


@pytest.mark.parametrize("previously_connected", [False, True])
async def test_network_shutdown_refuses_connect_on_retained_client(
    tmp_path: Path, mocker: MockerFixture, previously_connected: bool
) -> None:
    suffix = _suffix()
    switch, host = f"s{suffix}", f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(
        switch, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port()
    )
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await net.astart()
    sw = net.switch(switch)
    client = sw.async_client
    client._election_id = (0, 0)
    owner = asyncio.get_running_loop()
    sync_disconnecting = asyncio.Event()
    release = threading.Event()
    disconnect = sw.client.disconnect
    shutdown = None

    def pause_sync_disconnect() -> None:
        owner.call_soon_threadsafe(sync_disconnecting.set)
        release.wait(timeout=5.0)
        disconnect()

    try:
        if previously_connected:
            await client.connect()
            await client.disconnect()
        make_channel = mocker.spy(grpc.aio, "insecure_channel")
        mocker.patch.object(sw.client, "disconnect", side_effect=pause_sync_disconnect)
        shutdown = asyncio.create_task(net.astop())
        await asyncio.wait_for(sync_disconnecting.wait(), timeout=3.0)
        assert sw.bmv2.is_running()
        with pytest.raises(ConnectionError, match="network shutdown"):
            await client.connect(timeout=2.0)
        release.set()
        await shutdown
        with pytest.raises(ConnectionError, match="network shutdown"):
            await client.connect(timeout=2.0)
        make_channel.assert_not_called()
        assert client._channel is None
        assert client._loop is None
    finally:
        release.set()
        if shutdown is not None:
            await asyncio.gather(shutdown, return_exceptions=True)
        await client.disconnect()
        await net.astop()


async def test_stream_end_clears_state_and_allows_reconnect(tmp_path: Path) -> None:
    suffix = _suffix()
    switch = f"s{suffix}"
    host = f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(
        switch, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port()
    )
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await asyncio.to_thread(net.start)
    sw = net.switch(switch)
    client = sw.async_client
    client._election_id = (sw.client.election_id[0] + 1, 0)
    replacement = BMv2Switch(
        f"{switch}-replacement",
        device_id=client.device_id,
        grpc_port=client.grpc_address[1],
        thrift_port=sw.bmv2.thrift_port,
        bmv2_json=sw.compile_result.bmv2_json,
        port_to_iface={},
        log_dir=tmp_path / "restart-logs",
    )
    try:
        await client.connect()
        assert client.is_connected
        assert client.is_primary
        channel = client._channel
        stream_task = client._stream_task
        assert stream_task is not None
        await asyncio.to_thread(sw.bmv2.stop)
        await asyncio.wait_for(asyncio.shield(stream_task), timeout=5.0)
        assert not client.is_connected
        assert not client.is_primary
        assert channel.get_state() == grpc.ChannelConnectivity.SHUTDOWN
        assert client._channel is None
        assert client._stream_task is None
        with pytest.raises(ConnectionError):
            client.list_table_entries("MyIngress.ipv4_lpm")

        await asyncio.to_thread(replacement.start)
        await asyncio.to_thread(replacement.wait_until_ready)
        await client.connect()
        assert client.is_connected
        assert client.is_primary
        assert client._channel is not channel
        with pytest.raises(P4RuntimeError, match="no P4Info index"):
            _ = client.info_index
        await client.push_pipeline(
            sw.compile_result.p4info.read_bytes(), sw.compile_result.bmv2_json.read_bytes()
        )
        await client.insert_table_entry(
            "MyIngress.ipv4_lpm",
            {"hdr.ipv4.dstAddr": "10.0.1.0/24"},
            "MyIngress.set_egress_port",
            {"port": 2},
        )
        assert [entry["params"] async for entry in client.list_table_entries()] == [
            {"port": b"\x02"}
        ]
    finally:
        try:
            await client.disconnect()
        finally:
            try:
                await asyncio.to_thread(replacement.stop)
            finally:
                await asyncio.to_thread(net.stop)


@pytest.mark.parametrize("cancel_mode", ["task", "wait-for"])
async def test_cancelled_connect_releases_resources_and_can_retry(
    tmp_path: Path, mocker: MockerFixture, cancel_mode: str
) -> None:
    suffix = _suffix()
    switch = f"s{suffix}"
    host = f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(
        switch, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port()
    )
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await asyncio.to_thread(net.start)
    client = net.switch(switch).async_client
    client._election_id = (0, 0)
    consumer_started = asyncio.Event()
    allow_arbitration = asyncio.Event()
    real_consumer = client._stream_consumer

    async def hold_arbitration(stream_call: Any) -> None:
        consumer_started.set()
        await allow_arbitration.wait()
        await real_consumer(stream_call)

    mocker.patch.object(client, "_stream_consumer", new=hold_arbitration)
    attempt = asyncio.create_task(client.connect())
    try:
        await asyncio.wait_for(consumer_started.wait(), timeout=5.0)
        channel = client._channel
        stream = client._stream_call
        stream_task = client._stream_task
        assert stream_task is not None
        if cancel_mode == "wait-for":
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(attempt, timeout=0)
        else:
            attempt.cancel()
            with pytest.raises(asyncio.CancelledError):
                await attempt
        assert not client.is_connected
        assert channel.get_state() == grpc.ChannelConnectivity.SHUTDOWN
        assert stream.cancelled()
        assert stream_task.done()
        assert client._channel is None
        assert client._stream_task is None

        allow_arbitration.set()
        await client.connect()
        assert client.is_connected
        assert not client.is_primary
        assert client._channel is not channel
        assert [entry async for entry in client.list_table_entries("MyIngress.ipv4_lpm")] == []
    finally:
        attempt.cancel()
        await asyncio.gather(attempt, return_exceptions=True)
        try:
            await client.disconnect()
        finally:
            await asyncio.to_thread(net.stop)


# ---------------------------------------------------------------------------
# 2. Concurrent reads across multiple switches.
# ---------------------------------------------------------------------------


async def test_concurrent_reads_across_switches(tmp_path: Path) -> None:
    """Read each switch's routes concurrently and compare their full contents."""
    suffix = _suffix()
    names = [f"s{suffix}{i}" for i in (1, 2, 3)]
    topo = Topology()
    topo.add_host(f"h{suffix}", ip="10.0.0.1/24")
    for n in names:
        topo.add_switch(n, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(f"h{suffix}", names[0], port_b=1)

    net = Network(topo, log_dir=tmp_path / "logs")
    await asyncio.to_thread(net.start)
    async_clients = []
    try:
        expected = []
        for switch_number, name in enumerate(names, start=1):
            entries = []
            for subnet in (10, 20, 30, 40, 50):
                net.switch(name).client.insert_table_entry(
                    "MyIngress.ipv4_lpm",
                    {"hdr.ipv4.dstAddr": f"10.{switch_number}.{subnet}.0/24"},
                    "MyIngress.set_egress_port",
                    {"port": switch_number},
                )
                entries.append(
                    {
                        "table": "MyIngress.ipv4_lpm",
                        "match": {"hdr.ipv4.dstAddr": (bytes([10, switch_number, subnet, 0]), 24)},
                        "action": "MyIngress.set_egress_port",
                        "params": {"port": bytes([switch_number])},
                        "priority": None,
                    }
                )
            expected.append(entries)

        for n in names:
            ac = net.switch(n).async_client
            ac._election_id = (0, 0)
            async_clients.append(ac)
        await asyncio.gather(*(c.connect() for c in async_clients))

        async def _list_all(client: AsyncP4RuntimeClient) -> list[dict[str, Any]]:
            entries = [entry async for entry in client.list_table_entries("MyIngress.ipv4_lpm")]
            return sorted(entries, key=lambda entry: entry["match"]["hdr.ipv4.dstAddr"])

        sequential = [await _list_all(client) for client in async_clients]
        assert sequential == expected
        concurrent = await asyncio.gather(*(_list_all(client) for client in async_clients))
        assert concurrent == expected
    finally:
        try:
            await asyncio.gather(*(client.disconnect() for client in async_clients))
        finally:
            await asyncio.to_thread(net.stop)


# ---------------------------------------------------------------------------
# 3. RegisterEntry operations over the async P4Runtime channel.
# ---------------------------------------------------------------------------


@pytest.fixture
async def register_switch(tmp_path: Path) -> AsyncIterator[RunningSwitch]:
    suffix = _suffix()
    s = f"s{suffix}"
    h = f"h{suffix}"
    topo = Topology()
    topo.add_host(h, ip="10.0.0.1/24")
    topo.add_switch(s, p4_src=_REGISTER_DEMO, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(h, s, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await net.astart()
    try:
        yield net.switch(s)
    finally:
        await net.astop()


async def test_register_async_without_cli(
    register_switch: RunningSwitch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sw = register_switch
    client = sw.async_client
    client._election_id = (sw.client.election_id[0] + 1, 0)
    name = "MyIngress.test_register"
    wide = "MyIngress.wide_register"
    high = (1 << 159) | 0xCAFE
    with monkeypatch.context() as env:
        env.setenv("PATH", str(tmp_path))
        async with client:
            assert client.is_primary
            await asyncio.gather(
                client.write_register(name, 5, 0xCAFE),
                client.write_register(wide, 0, high),
                client.write_register(wide, 1, 17),
            )
            cell, full, wide_cells = await asyncio.gather(
                client.read_register(name, 5),
                client.read_register(name),
                client.read_register(wide),
            )
            assert cell == 0xCAFE
            assert full == [0] * 5 + [0xCAFE] + [0] * 10
            assert wide_cells == [high, 17]
            assert sw.client.read_register(wide, 0) == high
            with pytest.raises(NotPrimaryError):
                sw.client.write_register(wide, 0, 99)
            await client.write_register(wide, 0, 0)
            assert await client.read_register(wide) == [0, 17]
            with pytest.raises(NoSuchRegisterError):
                await client.read_register("missing_register")


async def test_async_register_backup_cannot_write(register_switch: RunningSwitch) -> None:
    sw = register_switch
    name = "MyIngress.test_register"
    sw.client.write_register(name, 0, 42)
    client = sw.async_client
    client._election_id = (0, 0)
    async with client:
        assert not client.is_primary
        assert await client.read_register(name, 0) == 42
        with pytest.raises(NotPrimaryError):
            await client.write_register(name, 0, 99)
        assert sw.client.read_register(name, 0) == 42
        sw.client.write_register(name, 0, 17)
        assert await client.read_register(name, 0) == 17


# ---------------------------------------------------------------------------
# 4. Disconnect during streaming.
# ---------------------------------------------------------------------------


async def test_disconnect_during_streaming(tmp_path: Path) -> None:
    suffix = _suffix()
    s = f"s{suffix}"
    h = f"h{suffix}"
    topo = Topology()
    topo.add_host(h, ip="10.0.0.1/24")
    topo.add_switch(s, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(h, s, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await asyncio.to_thread(net.start)
    try:
        sw = net.switch(s)
        client = sw.async_client
        client._election_id = (0, 0)
        await client.connect()
        # Start a list iterator but don't consume — then disconnect.
        ait = client.list_table_entries("MyIngress.ipv4_lpm")
        # Don't fully exhaust; disconnect should be clean even with an open iter.
        await client.disconnect()
        assert not client.is_connected
        # The iterator should be safe to drop without dangling tasks.
        del ait
    finally:
        await asyncio.to_thread(net.stop)


# ---------------------------------------------------------------------------
# 5. Mastership: secondary client cannot write.
# ---------------------------------------------------------------------------


async def test_mastership_secondary_rejects_writes(tmp_path: Path) -> None:
    suffix = _suffix()
    s = f"s{suffix}"
    h = f"h{suffix}"
    topo = Topology()
    topo.add_host(h, ip="10.0.0.1/24")
    topo.add_switch(s, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port())
    topo.add_link(h, s, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await asyncio.to_thread(net.start)
    try:
        sw = net.switch(s)
        client = sw.async_client
        # Force secondary status: election_id (0,0) is always lower than the
        # sync client's millisecond-time-since-epoch.
        client._election_id = (0, 0)
        await client.connect()
        try:
            assert not client.is_primary
            # Write should be rejected; BMv2 returns PERMISSION_DENIED for
            # non-primary writes, which we translate to NotPrimaryError.
            with pytest.raises(NotPrimaryError):
                await client.insert_table_entry(
                    "MyIngress.ipv4_lpm",
                    {"hdr.ipv4.dstAddr": "10.0.0.0/24"},
                    "MyIngress.set_egress_port",
                    {"port": 2},
                )
        finally:
            await client.disconnect()
    finally:
        await asyncio.to_thread(net.stop)


async def test_push_pipeline_without_primary_preserves_index_and_can_retry(tmp_path: Path) -> None:
    suffix = _suffix()
    switch = f"s{suffix}"
    host = f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(
        switch, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port()
    )
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await asyncio.to_thread(net.start)
    sw = net.switch(switch)
    client = sw.async_client
    client._election_id = (0, 0)
    info = sw.compile_result.p4info.read_bytes()
    config = sw.compile_result.bmv2_json.read_bytes()
    try:
        await client.connect()
        index = client.info_index
        channel = client._channel
        stream = client._stream_call
        with pytest.raises(NotPrimaryError) as raised:
            await client.push_pipeline(info, config)
        assert isinstance(raised.value.__cause__, grpc.aio.AioRpcError)
        assert raised.value.__cause__.code() == grpc.StatusCode.PERMISSION_DENIED
        assert client.is_connected
        assert client.info_index is index
        assert [entry async for entry in client.list_table_entries()] == []

        client._election_id = (sw.client.election_id[0] + 1, 0)
        request = p4runtime_pb2.StreamMessageRequest()
        request.arbitration.device_id = client.device_id
        request.arbitration.election_id.high = client.election_id[0]
        assert client._arbitration_event is not None
        client._arbitration_event.clear()
        assert client._outgoing is not None
        await client._outgoing.put(request)
        await asyncio.wait_for(client._arbitration_event.wait(), timeout=5.0)
        assert client.is_primary
        await client.push_pipeline(info, config)
        assert client.info_index is not index
        assert client._channel is channel
        assert client._stream_call is stream
        await client.insert_table_entry(
            "MyIngress.ipv4_lpm",
            {"hdr.ipv4.dstAddr": "10.0.1.0/24"},
            "MyIngress.set_egress_port",
            {"port": 2},
        )
        assert [entry["params"] async for entry in client.list_table_entries()] == [
            {"port": b"\x02"}
        ]
    finally:
        await net.astop()


@pytest.mark.parametrize("operation", ["read", "write"])
async def test_unconfigured_pipeline_does_not_imply_lost_primary(
    tmp_path: Path, operation: str
) -> None:
    compiler = P4Compiler(cache_dir=tmp_path / "compiler-cache")
    compiled = await asyncio.to_thread(compiler.compile, _SIMPLE_ROUTING)
    switch = BMv2Switch(
        f"s{_suffix()}",
        device_id=0,
        grpc_port=_free_port(),
        thrift_port=_free_port(),
        bmv2_json=compiled.bmv2_json,
        port_to_iface={},
        log_dir=tmp_path / "logs",
    )
    client = AsyncP4RuntimeClient(
        ("127.0.0.1", switch.grpc_port),
        device_id=0,
        election_id=(1, 0),
        info_index=P4InfoIndex.from_file(compiled.p4info),
    )
    await asyncio.to_thread(switch.start)
    try:
        await asyncio.to_thread(switch.wait_until_ready)
        await client.connect()
        index, channel, stream = client.info_index, client._channel, client._stream_call
        table, action = "MyIngress.ipv4_lpm", "MyIngress.set_egress_port"
        match = {"hdr.ipv4.dstAddr": "10.0.1.0/24"}
        assert client.is_connected and client.is_primary
        with pytest.raises(P4RuntimeError) as raised:
            if operation == "read":
                _ = [entry async for entry in client.list_table_entries(table)]
            else:
                await client.insert_table_entry(table, match, action, {"port": 2})
        assert type(raised.value) is P4RuntimeError
        assert isinstance(raised.value.__cause__, grpc.aio.AioRpcError)
        assert raised.value.__cause__.code() == grpc.StatusCode.FAILED_PRECONDITION
        assert client.is_connected and client.is_primary
        assert client.info_index is index
        assert client._channel is channel and client._stream_call is stream

        await client.push_pipeline(compiled.p4info.read_bytes(), compiled.bmv2_json.read_bytes())
        assert client.info_index is not index
        assert client._channel is channel and client._stream_call is stream
        await client.insert_table_entry(table, match, action, {"port": 2})
        assert [entry["params"] async for entry in client.list_table_entries(table)] == [
            {"port": b"\x02"}
        ]
        await client.delete_table_entry(table, match)
        assert [entry async for entry in client.list_table_entries(table)] == []
    finally:
        try:
            await client.disconnect()
        finally:
            await asyncio.to_thread(switch.stop)


@pytest.mark.parametrize(
    ("operation", "expected"),
    [
        ("duplicate", DuplicateEntryError),
        ("modify-missing", EntryNotFoundError),
        ("delete-missing", EntryNotFoundError),
    ],
)
async def test_table_write_decodes_batch_errors_and_remains_usable(
    tmp_path: Path, operation: str, expected: type[Exception]
) -> None:
    suffix = _suffix()
    switch, host = f"s{suffix}", f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(
        switch, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port()
    )
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await asyncio.to_thread(net.start)
    sw = net.switch(switch)
    client = sw.async_client
    client._election_id = (sw.client.election_id[0] + 1, 0)
    table, action = "MyIngress.ipv4_lpm", "MyIngress.set_egress_port"
    match = {"hdr.ipv4.dstAddr": "10.0.1.0/24"}
    missing = {"hdr.ipv4.dstAddr": "10.0.2.0/24"}
    try:
        await client.connect()
        index, channel, stream = client.info_index, client._channel, client._stream_call
        await client.insert_table_entry(table, match, action, {"port": 1})
        with pytest.raises(expected) as raised:
            if operation == "duplicate":
                await client.insert_table_entry(table, match, action, {"port": 1})
            elif operation == "modify-missing":
                await client.modify_table_entry(table, missing, action, {"port": 2})
            else:
                await client.delete_table_entry(table, missing)
        assert isinstance(raised.value.__cause__, grpc.aio.AioRpcError)
        assert raised.value.__cause__.code() == grpc.StatusCode.UNKNOWN
        assert client.is_connected and client.is_primary
        assert client.info_index is index
        assert client._channel is channel and client._stream_call is stream
        assert [entry["params"] async for entry in client.list_table_entries()] == [
            {"port": b"\x01"}
        ]
        await client.modify_table_entry(table, match, action, {"port": 2})
        assert [entry["params"] async for entry in client.list_table_entries()] == [
            {"port": b"\x02"}
        ]
        await client.delete_table_entry(table, match)
        assert [entry async for entry in client.list_table_entries()] == []
    finally:
        await net.astop()


async def test_primary_state_tracks_competing_clients(tmp_path: Path) -> None:
    suffix = _suffix()
    switch = f"s{suffix}"
    host = f"h{suffix}"
    topo = Topology()
    topo.add_host(host, ip="10.0.0.1/24")
    topo.add_switch(
        switch, p4_src=_SIMPLE_ROUTING, grpc_port=_free_port(), thrift_port=_free_port()
    )
    topo.add_link(host, switch, port_b=1)
    net = Network(topo, log_dir=tmp_path / "logs")
    await asyncio.to_thread(net.start)
    sw = net.switch(switch)
    first = sw.async_client
    election_high = sw.client.election_id[0]
    first._election_id = (election_high + 1, 0)
    second = AsyncP4RuntimeClient(
        first.grpc_address,
        device_id=first.device_id,
        info_index=first.info_index,
        election_id=(election_high + 2, 0),
    )
    table = "MyIngress.ipv4_lpm"
    match = {"hdr.ipv4.dstAddr": "10.0.1.0/24"}
    action = "MyIngress.set_egress_port"
    try:
        await first.connect()
        assert first.is_primary
        await first.insert_table_entry(table, match, action, {"port": 1})
        assert first._arbitration_event is not None
        first._arbitration_event.clear()

        await second.connect()
        await asyncio.wait_for(first._arbitration_event.wait(), timeout=5.0)
        assert first._arbitration.status.code == code_pb2.ALREADY_EXISTS
        assert not first.is_primary
        assert first.is_connected
        assert second.is_primary
        with pytest.raises(NotPrimaryError):
            await first.modify_table_entry(table, match, action, {"port": 2})
        await second.modify_table_entry(table, match, action, {"port": 2})
        assert [entry["params"] async for entry in first.list_table_entries(table)] == [
            {"port": b"\x02"}
        ]

        # Renew arbitration on the existing stream with a higher election ID.
        original_stream = first._stream_call
        first._election_id = (election_high + 3, 0)
        request = p4runtime_pb2.StreamMessageRequest()
        request.arbitration.device_id = first.device_id
        request.arbitration.election_id.high = first.election_id[0]
        request.arbitration.election_id.low = first.election_id[1]
        first._arbitration_event.clear()
        assert second._arbitration_event is not None
        second._arbitration_event.clear()
        assert first._outgoing is not None
        await first._outgoing.put(request)
        await asyncio.wait_for(first._arbitration_event.wait(), timeout=5.0)
        await asyncio.wait_for(second._arbitration_event.wait(), timeout=5.0)
        assert first._arbitration.status.code == code_pb2.OK
        assert first.is_primary
        assert first.is_connected
        assert first._stream_call is original_stream
        assert second._arbitration.status.code == code_pb2.ALREADY_EXISTS
        assert not second.is_primary
        assert second.is_connected
        with pytest.raises(NotPrimaryError):
            await second.delete_table_entry(table, match)
        await first.delete_table_entry(table, match)
        assert [entry async for entry in first.list_table_entries(table)] == []
    finally:
        try:
            await asyncio.gather(first.disconnect(), second.disconnect())
        finally:
            await asyncio.to_thread(net.stop)
