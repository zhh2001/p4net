"""Manage the lifecycle of a `simple_switch_grpc` process.

`BMv2Switch.start()` launches BMv2 in the caller's network namespace,
where the interfaces named in `port_to_iface` must already exist. BMv2
loads `bmv2_json` at startup when given a path and starts with `--no-p4`
when it is None. This argument and the BMv2 options appear before `--`.
The gRPC and CPU-port options follow the separator.

`Network` creates the links before starting the switches. It waits for
each BMv2 process to own its gRPC listener. In managed mode,
it then connects the P4Runtime clients and installs the pipelines.
"""

from __future__ import annotations

import json
import logging
import math
import shutil
import socket
import subprocess
import time
from collections.abc import Mapping
from contextlib import ExitStack
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path
from types import TracebackType

from pyroute2 import DiagSocket
from pyroute2.netlink.diag import SS_LISTEN
from pyroute2.netlink.exceptions import NetlinkError

from p4net.runtime.exceptions import BMv2NotFoundError, BMv2StartupError

logger = logging.getLogger(__name__)

_VALID_LOG_LEVELS: frozenset[str] = frozenset({"trace", "debug", "info", "warn", "error"})
_READY_POLL_INTERVAL = 0.1


def _validate_timeout(value: float, name: str) -> None:
    try:
        valid = (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
            and value > 0
        )
    except OverflowError:
        valid = False
    if not valid:
        raise ValueError(f"{name} must be a finite positive number")


def _supports_thrift(binary: str) -> bool:
    """Check the actual launch command, which may be a toolchain wrapper."""
    try:
        result = subprocess.run(
            [binary, "--help"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=5,
            check=True,
            start_new_session=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise BMv2StartupError(f"cannot inspect {binary!r} --help: {exc}") from exc
    return b"--thrift-port" in result.stdout.split()


def _allocate_cli_port(reserved_ports: set[int]) -> int:
    """Exclude all planned gRPC ports and even CLI servers still starting up."""
    with ExitStack() as held:
        while True:
            # Keep rejected ports bound so the kernel cannot offer them again.
            sock = held.enter_context(socket.socket())
            sock.bind(("0.0.0.0", 0))
            port = int(sock.getsockname()[1])
            if port not in reserved_ports:
                reserved_ports.add(port)
                return port


def _listener_matches(
    host: str, addresses: set[IPv4Address | IPv6Address], *, ipv6_only: bool
) -> bool:
    listener = ip_address(host)
    if isinstance(listener, IPv6Address) and listener.ipv4_mapped is not None:
        listener = listener.ipv4_mapped
    for address in addresses:
        if listener == address:
            return True
        if listener.version == address.version:
            if listener.is_unspecified or address.is_unspecified:
                return True
        elif isinstance(listener, IPv6Address) and listener.is_unspecified and not ipv6_only:
            return True
    return False


class BMv2Switch:
    """Process lifecycle wrapper for a single `simple_switch_grpc` instance."""

    def __init__(
        self,
        name: str,
        *,
        device_id: int,
        grpc_port: int,
        bmv2_json: Path | None,
        port_to_iface: Mapping[int, str],
        log_dir: Path,
        pcap_dir: Path | None = None,
        cpu_port: int | None = None,
        log_level: str = "info",
        grpc_bind_addr: str = "127.0.0.1",
        binary: str = "simple_switch_grpc",
        startup_timeout: float = 10.0,
    ) -> None:
        if not name:
            raise ValueError("BMv2Switch name must be non-empty")
        if not isinstance(log_level, str) or log_level not in _VALID_LOG_LEVELS:
            raise ValueError(
                f"invalid log_level {log_level!r}: must be one of {sorted(_VALID_LOG_LEVELS)}"
            )
        _validate_timeout(startup_timeout, "startup_timeout")
        self._name = name
        self._device_id = device_id
        self._grpc_port = grpc_port
        self._thrift_enabled = False
        self._bmv2_json = Path(bmv2_json) if bmv2_json is not None else None
        self._port_to_iface: dict[int, str] = dict(port_to_iface)
        self._log_dir = Path(log_dir)
        self._pcap_dir = Path(pcap_dir) if pcap_dir is not None else None
        self._cpu_port = cpu_port
        self._log_level = log_level
        self._grpc_bind_addr = grpc_bind_addr
        self._binary = binary
        self._startup_timeout = startup_timeout

        self._proc: subprocess.Popen[bytes] | None = None
        self._log_file_handle: object | None = None  # an open file, kept alive
        self._started = False
        self._boot_timestamp_us: int | None = None

    # Properties ---------------------------------------------------------

    @property
    def name(self) -> str:
        """The switch name (used as the basename of the log file)."""
        return self._name

    @property
    def pid(self) -> int | None:
        """OS process ID, or ``None`` if the switch has not been started."""
        return None if self._proc is None else self._proc.pid

    @property
    def grpc_address(self) -> str:
        """``host:port`` string the P4Runtime gRPC server binds to."""
        return f"{self._grpc_bind_addr}:{self._grpc_port}"

    @property
    def log_file(self) -> Path:
        """Path to the BMv2 log file inside ``log_dir``."""
        return self._log_dir / f"{self._name}.log"

    @property
    def device_id(self) -> int:
        """P4Runtime device ID this switch reports as."""
        return self._device_id

    @property
    def thrift_port(self) -> int | None:
        """Current port for the optional BMv2 CLI, or `None` if unavailable.

        Thrift-enabled builds bind a single wildcard listener on a port
        assigned by the kernel. Only report a listener owned by this child.
        """
        if not self._thrift_enabled or not self.is_running():
            return None
        try:
            owned = self._socket_inodes()
            # BMv2's CLI server listens on INADDR_ANY. The namespace table
            # also includes other processes, so match the child's descriptors.
            ports = set()
            with Path(f"/proc/{self.pid}/net/tcp").open() as table:
                for line in table:
                    fields = line.split()
                    if (
                        len(fields) < 10
                        or fields[3] != "0A"
                        or f"socket:[{fields[9]}]" not in owned
                    ):
                        continue
                    host, port = fields[1].split(":")
                    if host == "00000000" and int(port, 16) != self._grpc_port:
                        ports.add(int(port, 16))
        except OSError as exc:
            logger.debug("Cannot inspect BMv2 %r CLI port: %s", self._name, exc)
            return None
        return ports.pop() if len(ports) == 1 and self.is_running() else None

    @property
    def grpc_port(self) -> int:
        """gRPC port the P4Runtime server bound to (host portion is ``grpc_bind_addr``)."""
        return self._grpc_port

    @property
    def boot_timestamp_us(self) -> int | None:
        """Unix microseconds recorded immediately before ``subprocess.Popen``.

        ``None`` before launch or after stop. BMv2 initializes its ingress
        clock separately during process initialization.

        Adding the process-relative INT timestamp estimates the packet's
        arrival time::

            estimated_arrival_us = bmv2.boot_timestamp_us + shim.ingress_timestamp_us
        """
        return self._boot_timestamp_us

    # Argv construction --------------------------------------------------

    def _build_argv(self, *, cli_port: int = 0) -> list[str]:
        argv: list[str] = [
            self._binary,
            "--device-id",
            str(self._device_id),
        ]
        for port in sorted(self._port_to_iface):
            argv += ["-i", f"{port}@{self._port_to_iface[port]}"]
        if self._thrift_enabled:
            # Omitting this flag on a Thrift build would bind every switch to 9090.
            argv += ["--thrift-port", str(cli_port)]
        argv += [
            "--log-console",
            "--log-flush",
            "-L",
            self._log_level,
        ]
        if self._pcap_dir is not None:
            argv += ["--pcap", str(self._pcap_dir)]
        # The BMv2 core parser handles the JSON path and --no-p4 before the
        # separator. The simple_switch_grpc target parser handles what follows.
        argv.append("--no-p4" if self._bmv2_json is None else str(self._bmv2_json))
        argv.append("--")
        argv += ["--grpc-server-addr", f"{self._grpc_bind_addr}:{self._grpc_port}"]
        if self._cpu_port is not None:
            argv += ["--cpu-port", str(self._cpu_port)]
        return argv

    # Lifecycle ----------------------------------------------------------

    def start(self, *, reserved_ports: set[int] | None = None) -> None:
        """Launch BMv2 without waiting for gRPC readiness.

        When starting several switches, share a set of their gRPC ports.
        Each optional CLI port selected at launch is added to this set.
        """
        if self._started:
            raise BMv2StartupError(f"BMv2 {self._name!r} already started (pid={self.pid})")
        binary_path = shutil.which(self._binary)
        if binary_path is None:
            raise BMv2NotFoundError(f"binary {self._binary!r} not found on PATH")

        self._log_dir.mkdir(parents=True, exist_ok=True)
        if self._pcap_dir is not None:
            self._pcap_dir.mkdir(parents=True, exist_ok=True)

        self._thrift_enabled = _supports_thrift(binary_path)
        cli_port = 0
        if self._thrift_enabled and reserved_ports is not None:
            # BMv2 can bind its CLI socket after gRPC is ready. Select a port
            # outside the network's planned ports before launching the child.
            reserved_ports.add(self._grpc_port)
            try:
                cli_port = _allocate_cli_port(reserved_ports)
            except OSError as exc:
                raise BMv2StartupError(f"cannot allocate BMv2 CLI port: {exc}") from exc
        argv = self._build_argv(cli_port=cli_port)
        # Replace argv[0] with the absolute path so PATH lookups don't
        # surprise us at exec time.
        argv[0] = binary_path
        log_path = self.log_file
        log_handle = log_path.open("ab")
        self._log_file_handle = log_handle
        logger.debug("BMv2 %r starting: %s", self._name, argv)
        # Record the launch time as close to Popen as possible. The INT
        # example uses it to estimate arrival times from BMv2 timestamps.
        self._boot_timestamp_us = time.time_ns() // 1000
        try:
            self._proc = subprocess.Popen(
                argv,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                bufsize=0,
                close_fds=True,
                # The CLI owns shutdown. Terminal Ctrl-C cancels its current command.
                start_new_session=True,
            )
        except OSError as exc:
            log_handle.close()
            self._log_file_handle = None
            self._boot_timestamp_us = None
            raise BMv2StartupError(f"failed to spawn BMv2 {self._name!r}: {exc}") from exc
        self._started = True
        logger.debug("BMv2 %r started (pid=%d, log=%s)", self._name, self._proc.pid, log_path)

    def wait_until_ready(self, *, timeout: float | None = None) -> None:
        """Wait until this process owns its gRPC listener, or fail.

        A listener owned by another process, including a shared gRPC port,
        raises ``BMv2StartupError``. The caller remains responsible for stopping
        the child after failure; the context manager handles this automatically.

        Timeouts must be finite positive numbers, excluding bool. None uses
        the startup_timeout supplied at construction. Invalid values raise ValueError.
        """
        if not self._started or self._proc is None:
            raise BMv2StartupError(f"BMv2 {self._name!r} has not been started; call start() first")
        effective_timeout = self._startup_timeout if timeout is None else timeout
        _validate_timeout(effective_timeout, "timeout")
        deadline = time.monotonic() + effective_timeout
        start_time = time.monotonic()
        polls = 0
        last_observation: dict[str, object] | None = None
        try:
            addresses = {
                ip_address(info[4][0])
                for info in socket.getaddrinfo(
                    self._grpc_bind_addr, self._grpc_port, type=socket.SOCK_STREAM
                )
            }
        except OSError as exc:
            raise BMv2StartupError(
                f"cannot resolve BMv2 gRPC address {self.grpc_address}: {exc}"
            ) from exc
        while time.monotonic() < deadline:
            if not self.is_running():
                rc = self.returncode()
                raise BMv2StartupError(
                    f"BMv2 {self._name!r} exited before becoming ready "
                    f"(returncode={rc}); see {self.log_file}"
                )
            try:
                grpc_inodes = self._listening_inodes(addresses)
                # Read descriptors after the listener snapshot so a newly opened
                # socket is not mistaken for a socket owned by another process.
                owned_inodes = self._socket_inodes()
            except (OSError, NetlinkError) as exc:
                if not self.is_running():
                    continue
                raise BMv2StartupError(
                    f"cannot inspect BMv2 {self._name!r} listeners (pid={self.pid}): {exc}"
                ) from exc
            polls += 1
            last_observation = {
                "elapsed_seconds": time.monotonic() - start_time,
                "grpc_socket_inodes": sorted(grpc_inodes),
                "owned_socket_inodes": sorted(owned_inodes),
            }
            if grpc_inodes - owned_inodes:
                raise BMv2StartupError(
                    f"BMv2 {self._name!r} gRPC port {self._grpc_port} is already in use "
                    f"by another process; see {self.log_file}"
                )
            if grpc_inodes and self.is_running():
                elapsed = time.monotonic() - start_time
                logger.debug("BMv2 %r became ready after %.3fs", self._name, elapsed)
                return
            time.sleep(_READY_POLL_INTERVAL)
        message = (
            f"BMv2 {self._name!r} did not open its gRPC port within "
            f"{effective_timeout}s; see {self.log_file}"
        )
        diagnostic = self._save_startup_diagnostics(
            timeout=effective_timeout,
            elapsed=time.monotonic() - start_time,
            polls=polls,
            last_observation=last_observation,
        )
        if diagnostic is not None:
            message += f"; startup diagnostics: {diagnostic}"
        raise BMv2StartupError(message)

    def _save_startup_diagnostics(
        self,
        *,
        timeout: float,
        elapsed: float,
        polls: int,
        last_observation: dict[str, object] | None,
    ) -> Path | None:
        """Preserve the timeout scene before the caller stops the child."""
        try:
            proc = Path(f"/proc/{self.pid}")
            errors: dict[str, str] = {}

            def read(path: Path) -> str | None:
                try:
                    return path.read_text(errors="replace")
                except OSError as exc:
                    errors[str(path.relative_to(proc))] = str(exc)
                    return None

            process = None
            tasks = []
            # An earlier readiness poll may already have reaped the child.
            # Its old PID can then belong to another process.
            if self._proc is not None and self._proc.returncode is None:
                try:
                    tasks = sorted((proc / "task").iterdir())
                except OSError as exc:
                    errors["task"] = str(exc)
                process = {
                    name: read(proc / name)
                    for name in ("status", "stat", "schedstat", "wchan", "syscall", "stack", "maps")
                }
            record = {
                "schema_version": 1,
                "pid": self.pid,
                "argv": None if self._proc is None else self._proc.args,
                "timeout_seconds": timeout,
                "elapsed_seconds": elapsed,
                "completed_polls": polls,
                "last_observation": last_observation,
                "process": process,
                "threads": {
                    task.name: {
                        name: read(task / name) for name in ("status", "wchan", "syscall", "stack")
                    }
                    for task in tasks
                },
                "read_errors": errors,
                # Poll after procfs capture: reaping a dead child earlier could
                # allow its PID to be reused while these files are being read.
                "returncode": self.returncode(),
            }
            content = json.dumps(record, indent=2) + "\n"
            path = self._log_dir / f"{self._name}.startup-{self.pid}-{time.time_ns()}.json"
            with path.open("x", encoding="utf-8") as output:
                output.write(content)
            return path
        except Exception:
            logger.debug("Cannot save BMv2 %r startup diagnostics", self._name, exc_info=True)
            return None

    def _listening_inodes(self, addresses: set[IPv4Address | IPv6Address]) -> set[str]:
        grpc_inodes: set[str] = set()
        with DiagSocket() as diag:
            diag.bind()
            families = [socket.AF_INET]
            if socket.has_ipv6:
                families.append(socket.AF_INET6)
            for family in families:
                for listener in diag.get_sock_stats(family=family, states=1 << SS_LISTEN):
                    if listener["idiag_sport"] == self._grpc_port and _listener_matches(
                        listener["idiag_src"],
                        addresses,
                        ipv6_only=bool(listener.get_attr("INET_DIAG_SKV6ONLY")),
                    ):
                        grpc_inodes.add(f"socket:[{listener['idiag_inode']}]")
        return grpc_inodes

    def _socket_inodes(self) -> set[str]:
        inodes: set[str] = set()
        for fd in Path(f"/proc/{self.pid}/fd").iterdir():
            try:
                target = str(fd.readlink())
            except FileNotFoundError:
                continue  # The child may close a descriptor during the scan.
            if target.startswith("socket:["):
                inodes.add(target)
        return inodes

    def stop(self, *, timeout: float = 5.0) -> None:
        """Send SIGTERM, escalate to SIGKILL on timeout. Idempotent.

        The timeout must be a finite positive number, excluding bool. Invalid
        values raise ValueError before checking process state or sending signals.
        """
        _validate_timeout(timeout, "timeout")
        if self._proc is None:
            return
        if self._proc.poll() is not None:
            self._cleanup_log()
            logger.debug("BMv2 %r already exited (rc=%s)", self._name, self._proc.returncode)
            return
        logger.debug("BMv2 %r SIGTERM", self._name)
        self._proc.terminate()
        try:
            self._proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            logger.debug(
                "BMv2 %r did not exit in %.1fs after SIGTERM; sending SIGKILL",
                self._name,
                timeout,
            )
            self._proc.kill()
            try:
                self._proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                # Truly unkillable; bail without raising. The caller will see
                # the process via /proc and can decide what to do.
                logger.debug("BMv2 %r did not exit even after SIGKILL", self._name)
                return
        logger.debug("BMv2 %r exited with rc=%s", self._name, self._proc.returncode)
        self._cleanup_log()

    def kill(self) -> None:
        """Send SIGKILL immediately. Idempotent."""
        if self._proc is None:
            return
        if self._proc.poll() is not None:
            self._cleanup_log()
            return
        logger.debug("BMv2 %r SIGKILL (direct)", self._name)
        self._proc.kill()
        try:
            self._proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            return
        self._cleanup_log()

    def is_running(self) -> bool:
        """``True`` while the BMv2 child process is still alive."""
        if self._proc is None:
            return False
        return self._proc.poll() is None

    def returncode(self) -> int | None:
        """Process exit code, or ``None`` if it has not exited yet."""
        if self._proc is None:
            return None
        return self._proc.poll()

    def _cleanup_log(self) -> None:
        handle = self._log_file_handle
        # Reset the boot timestamp alongside log cleanup so it becomes None
        # on every shutdown path (stop / kill / already-exited).
        self._boot_timestamp_us = None
        if handle is None:
            return
        try:
            close = getattr(handle, "close", None)
            if callable(close):
                close()
        finally:
            self._log_file_handle = None

    # Context manager ----------------------------------------------------

    def __enter__(self) -> BMv2Switch:
        self.start()
        try:
            self.wait_until_ready()
        except BaseException:
            try:
                self.stop()
            finally:
                pass
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.stop()

    def __repr__(self) -> str:
        state = "running" if self.is_running() else "stopped"
        return (
            f"BMv2Switch(name={self._name!r}, grpc={self.grpc_address}, "
            f"pid={self.pid}, state={state})"
        )
