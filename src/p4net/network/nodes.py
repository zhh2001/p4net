"""Read-only handles to running hosts and switches.

Both classes are pure data + thin convenience wrappers. They do NOT manage
lifecycle — the `Network` orchestrator does. They expose enough of the
underlying primitives (namespace, BMv2 process, P4Runtime client) that test
code and applications can do interesting things without reaching into the
orchestrator's internals.
"""

from __future__ import annotations

import asyncio
import math
import os
import selectors
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import IO

from p4net.compiler import CompileResult
from p4net.control import AsyncP4RuntimeClient, P4RuntimeClient
from p4net.network.exceptions import NetworkError, NetworkNotRunningError
from p4net.runtime import BMv2Switch, NetworkNamespace, NSProcess
from p4net.topo import Host, P4Switch


def _strip_mask(cidr: str) -> str:
    return cidr.split("/", 1)[0] if "/" in cidr else cidr


def _stream_ping(process: NSProcess, timeout: int, on_line: Callable[[str], None]) -> int:
    stream = process.stdout
    assert stream is not None
    pending = bytearray()
    with stream, selectors.DefaultSelector() as selector:
        selector.register(stream, selectors.EVENT_READ)

        def drain(seconds: int) -> int:
            deadline = time.monotonic() + seconds
            while True:
                newline = pending.find(b"\n")
                if newline != -1:
                    line = pending[:newline].decode("utf-8", errors="replace")
                    del pending[: newline + 1]
                    on_line(line)
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(remaining):
                    raise subprocess.TimeoutExpired("ping", seconds)
                data = os.read(stream.fileno(), 4096)
                if not data:
                    if pending:
                        line = pending.decode("utf-8", errors="replace")
                        pending.clear()
                        on_line(line)
                    return process.wait(timeout=max(0, deadline - time.monotonic()))
                pending.extend(data)

        try:
            return drain(timeout)
        except (KeyboardInterrupt, subprocess.TimeoutExpired) as exc:
            # iputils prints its final statistics when interrupted.
            process.send_signal(signal.SIGINT)
            try:
                result = drain(1)
            except subprocess.TimeoutExpired:
                process.kill()
                result = process.wait()
            if isinstance(exc, KeyboardInterrupt):
                raise
            return result


class RunningHost:
    """A host that has been brought up and is ready to run commands."""

    def __init__(
        self,
        host: Host,
        namespace: NetworkNamespace,
        interfaces: Mapping[str, str | None],
        interfaces6: Mapping[str, str | None] | None = None,
    ) -> None:
        self._host = host
        self._namespace = namespace
        self._interfaces: dict[str, str | None] = dict(interfaces)
        self._interfaces6: dict[str, str | None] = dict(interfaces6 or {})

    @property
    def name(self) -> str:
        """The host's name as declared in the topology."""
        return self._host.name

    @property
    def descriptor(self) -> Host:
        """The ``Host`` topology descriptor that produced this runtime."""
        return self._host

    @property
    def namespace(self) -> NetworkNamespace:
        """The Linux network namespace this host runs in."""
        return self._namespace

    @property
    def interfaces(self) -> Mapping[str, str | None]:
        """Map of interface name → IPv4 CIDR (or ``None``) for this host."""
        return self._interfaces

    @property
    def interfaces6(self) -> Mapping[str, str | None]:
        """Map of interface name → IPv6 CIDR (or ``None``) for this host."""
        return self._interfaces6

    @property
    def primary_ip(self) -> str | None:
        """Address of the first configured IPv4 interface (without /mask), or None."""
        for cidr in self._interfaces.values():
            if cidr:
                return _strip_mask(cidr)
        return None

    @property
    def primary_ip6(self) -> str | None:
        """Address of the first configured IPv6 interface (without /mask), or None."""
        for cidr in self._interfaces6.values():
            if cidr:
                return _strip_mask(cidr)
        return None

    def exec(
        self,
        argv: Sequence[str],
        *,
        timeout: float | None = None,
        check: bool = True,
        capture_output: bool = False,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        """Run ``argv`` synchronously inside the host's namespace.

        Args:
            argv: Command and arguments to execute.
            timeout: Per-call timeout in seconds.
            check: Raise ``subprocess.CalledProcessError`` on rc != 0.
            capture_output: Capture stdout/stderr instead of inheriting.
            env: Optional environment variable overrides.

        Returns:
            The completed ``subprocess.CompletedProcess``.
        """
        return self._namespace.exec(
            argv,
            timeout=timeout,
            check=check,
            capture_output=capture_output,
            env=env,
        )

    def popen(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        stdout: int | IO[bytes] | None = None,
        stderr: int | IO[bytes] | None = None,
        stdin: int | IO[bytes] | None = None,
    ) -> NSProcess:
        """Spawn a long-running process inside the host's namespace.

        Returns an ``NSProcess`` whose lifecycle the caller manages.
        """
        return self._namespace.popen(argv, env=env, stdout=stdout, stderr=stderr, stdin=stdin)

    def ping(
        self,
        dst: str | RunningHost,
        *,
        count: int = 1,
        timeout: float = 2.0,
        force_ipv6: bool = False,
    ) -> bool:
        """Send at most ``count`` echo requests; return True if any reply arrived.

        ``timeout`` is passed to ``ping -W`` in seconds, including fractions.
        A process timeout covers the default one-second send interval and stops
        ping with SIGINT so replies already received still count as success.

        Auto-selects IPv4 vs IPv6 based on the target string (``:`` → IPv6),
        or pass ``force_ipv6=True`` to force the IPv6 path. When ``dst`` is a
        ``RunningHost``, the IPv4 primary is preferred (least surprise
        for existing callers); pass ``force_ipv6=True`` plus a string target
        if you need IPv6 explicitly.
        """
        argv, deadline = self._ping_arguments(dst, count, timeout, force_ipv6)
        with self._namespace.popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                process.communicate(timeout=deadline)
            except subprocess.TimeoutExpired:
                process.send_signal(signal.SIGINT)
                try:
                    process.communicate(timeout=1.0)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.communicate()
            return process.wait() == 0

    def _ping_with_output(
        self,
        dst: str,
        *,
        count: int,
        timeout: float,
        force_ipv6: bool,
        on_line: Callable[[str], None],
    ) -> int:
        argv, deadline = self._ping_arguments(dst, count, timeout, force_ipv6)
        argv[-1:-1] = ["-n", "--"]
        with self._namespace.popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=dict(os.environ, LC_ALL="C.UTF-8"),
        ) as process:
            return _stream_ping(process, deadline, on_line)

    @staticmethod
    def _ping_arguments(
        dst: str | RunningHost, count: int, timeout: float, force_ipv6: bool
    ) -> tuple[list[str], int]:
        if isinstance(dst, RunningHost):
            target = dst.primary_ip6 if force_ipv6 else dst.primary_ip
            if target is None and not force_ipv6:
                target = dst.primary_ip6
            if target is None:
                raise NetworkError(f"cannot ping host {dst.name!r}: no primary IP configured")
        else:
            target = dst
        probes = int(count)
        deadline = math.ceil(max(probes * timeout, probes - 1 + timeout)) + 1
        return [
            "ping",
            "-6" if force_ipv6 or ":" in target else "-4",
            "-c",
            str(probes),
            "-W",
            str(timeout).removesuffix(".0"),
            target,
        ], deadline

    def __repr__(self) -> str:
        return f"RunningHost(name={self.name!r}, primary_ip={self.primary_ip!r})"


class RunningSwitch:
    """A running BMv2 switch with a P4Runtime client in managed mode."""

    def __init__(
        self,
        switch: P4Switch,
        bmv2: BMv2Switch,
        client: P4RuntimeClient | None,
        compile_result: CompileResult | None,
    ) -> None:
        self._switch = switch
        self._bmv2 = bmv2
        self._client = client
        self._compile_result = compile_result
        self._async_client: AsyncP4RuntimeClient | None = None
        self._async_client_lock = threading.Lock()
        self._stopped = False

    @property
    def name(self) -> str:
        """The switch's name as declared in the topology."""
        return self._switch.name

    @property
    def descriptor(self) -> P4Switch:
        """The ``P4Switch`` topology descriptor that produced this runtime."""
        return self._switch

    @property
    def bmv2(self) -> BMv2Switch:
        """The wrapped BMv2 process (PID, gRPC address, log file)."""
        return self._bmv2

    @property
    def client(self) -> P4RuntimeClient:
        """The P4Runtime gRPC client connected to this switch.

        Once network shutdown starts closing switch clients, calling
        ``connect()`` on this client raises ``p4net.control.ConnectionError``.

        Raises:
            NetworkError: if the network uses an external controller.
        """
        if self._client is None:
            raise NetworkError(f"switch {self.name!r} uses an external controller")
        return self._client

    @property
    def compile_result(self) -> CompileResult:
        """The compiler output (BMv2 JSON + P4Info paths) used by this switch.

        Raises:
            NetworkError: if the network uses an external controller.
        """
        if self._compile_result is None:
            raise NetworkError(f"switch {self.name!r} uses an external controller")
        return self._compile_result

    @property
    def log_file(self) -> Path:
        """Path to the BMv2 log file."""
        return self._bmv2.log_file

    @property
    def boot_timestamp_us(self) -> int:
        """Unix microseconds recorded just before launching this switch's BMv2 process.

        Adding the switch's process-relative ``ingress_timestamp_us`` estimates
        the packet's arrival time::

            estimated_arrival_us = switch.boot_timestamp_us + shim.ingress_timestamp_us

        BMv2 initializes its ``ingress_global_timestamp`` clock after launch.

        Raises:
            NetworkNotRunningError: if the underlying BMv2 process has not
                been started (or has already been stopped).
        """
        ts = self._bmv2.boot_timestamp_us
        if ts is None:
            raise NetworkNotRunningError(
                f"switch {self.name!r} has no boot timestamp; BMv2 is not running"
            )
        return ts

    @property
    def async_client(self) -> AsyncP4RuntimeClient:
        """Lazy-constructed async P4Runtime client for this switch.

        Returns an **unconnected** ``AsyncP4RuntimeClient``. Call
        ``await async_client.connect()`` to attach. The async client
        shares the sync client's P4Info cache and reads the current
        P4Info from the switch on each new connection.

        The async client generates its own timestamp-based election ID
        on first connection. Its primary status is independent of the
        sync client's. To choose an election ID explicitly, construct an
        ``AsyncP4RuntimeClient`` yourself. A higher election ID can
        take primary status from an existing client; ``(0, 0)`` permits
        a backup connection for reads.

        Concurrent accesses share the cached instance. ``Network.stop()``
        and ``Network.astop()`` close it on its owning event loop and clear it.
        Calling ``connect()`` on that instance during or after its shutdown
        raises ``p4net.control.ConnectionError``.

        Raises:
            NetworkNotRunningError: if the network has retired this switch during shutdown.
            NetworkError: if the network uses an external controller.

        **Stable** in p4net 1.x since version 1.7.0 — see
        ``AsyncP4RuntimeClient``.
        """
        with self._async_client_lock:
            if self._stopped:
                raise NetworkNotRunningError(f"switch {self.name!r} is not running")
            if self._async_client is None:
                sync_client = self.client
                client = AsyncP4RuntimeClient(
                    grpc_address=("127.0.0.1", self._bmv2.grpc_port),
                    device_id=self._bmv2.device_id,
                    thrift_address=("127.0.0.1", self._bmv2.thrift_port),
                )
                client._pipeline_state = sync_client._pipeline_state
                client._read_pipeline_on_first_connect = True
                self._async_client = client
            return self._async_client

    def _take_async_client_for_stop(
        self,
    ) -> tuple[AsyncP4RuntimeClient, asyncio.AbstractEventLoop | None] | None:
        """Retire the switch handle and its cached client, and return the cleanup owner."""
        with self._async_client_lock:
            self._stopped = True
            client = self._async_client
            if client is None:
                return None
            loop = client._retire()
            self._async_client = None
            return client, loop

    def __repr__(self) -> str:
        return f"RunningSwitch(name={self.name!r}, grpc={self._bmv2.grpc_address!r})"


__all__ = ["RunningHost", "RunningSwitch"]
