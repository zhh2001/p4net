"""Unit tests for `p4net.cli.dispatcher.CommandDispatcher`. Network mocked."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from p4net.cli import CommandDispatcher
from p4net.cli.exceptions import CLIExit, CLIUsageError
from p4net.network import Network


def _make_host(
    name: str,
    primary_ip: str | None,
    ifaces: dict[str, str | None],
    *,
    primary_ip6: str | None = None,
    ifaces6: dict[str, str | None] | None = None,
) -> MagicMock:
    h = MagicMock(name=f"RunningHost-{name}")
    h.primary_ip = primary_ip
    h.primary_ip6 = primary_ip6
    h.interfaces = ifaces
    h.interfaces6 = ifaces6 or {}
    return h


def _make_switch(name: str, *, grpc: str = "127.0.0.1:50051", pid: int = 12345) -> MagicMock:
    s = MagicMock(name=f"RunningSwitch-{name}")
    bmv2 = MagicMock()
    bmv2.grpc_address = grpc
    bmv2.thrift_port = None
    bmv2.pid = pid
    bmv2.log_file = Path(f"/tmp/{name}.log")
    s.bmv2 = bmv2
    return s


def _make_network(
    *,
    hosts: dict[str, MagicMock] | None = None,
    switches: dict[str, MagicMock] | None = None,
    log_dir: Path | None = Path("/tmp/p4net-logs"),
    is_running: bool = True,
) -> MagicMock:
    net = MagicMock(spec=Network)
    net.hosts = hosts or {}
    net.switches = switches or {}
    net.is_running = is_running
    net.external_controller = False
    net.log_dir = log_dir if log_dir is not None else MagicMock(side_effect=RuntimeError)
    net.host = lambda name: net.hosts[name]
    net.switch = lambda name: net.switches[name]
    net.pingall = MagicMock(return_value={})
    return net


@pytest.fixture
def two_host_network() -> MagicMock:
    h1 = _make_host("h1", "10.0.0.1", {"h1-eth0": "10.0.0.1/24"})
    h2 = _make_host("h2", "10.0.0.2", {"h2-eth0": "10.0.0.2/24"})
    s1 = _make_switch("s1")
    return _make_network(
        hosts={"h1": h1, "h2": h2},
        switches={"s1": s1},
    )


# ---------------------------------------------------------------------------
# Empty / comment / unknown
# ---------------------------------------------------------------------------


def test_empty_line_returns_empty(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    assert d.dispatch("") == ""
    assert d.dispatch("   ") == ""


def test_comment_line_returns_empty(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    assert d.dispatch("# this is a comment") == ""


def test_unknown_command_raises(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    with pytest.raises(CLIUsageError, match="unknown command"):
        d.dispatch("nope")


def test_invalid_quotes_raise(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    with pytest.raises(CLIUsageError, match="could not parse"):
        d.dispatch('h1 cmd "unterminated')


# ---------------------------------------------------------------------------
# help / exit
# ---------------------------------------------------------------------------


def test_help_lists_every_command(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    out = d.dispatch("help")
    general, hosts, switches = out.split("\n\n")
    assert general.startswith("General commands\n")
    assert hosts.startswith("Host commands\n")
    assert switches.startswith("Switch commands\n")
    for cmd in ("help", "exit", "quit", "status", "hosts", "switches", "pingall"):
        assert f"  {cmd} " in general
    assert "<host> ping" in hosts
    assert "<host> cmd" in hosts
    assert "<host> ifconfig" in hosts
    assert "<switch> table add" in switches
    assert max(map(len, out.splitlines())) <= 60
    lines = switches.splitlines()
    listen = next(i for i, line in enumerate(lines) if "<switch> packet listen" in line)
    default = next(line for line in lines if "<switch> table default show" in line)
    description_column = lines[listen].index("Show PacketIns")
    assert default.index("Show the current default") == description_column
    assert lines[listen + 1 :]
    assert all(len(line) - len(line.lstrip()) == description_column for line in lines[listen + 1 :])


def test_help_for_specific_topic(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    out = d.dispatch("help status")
    assert "status" in out
    assert "running" in out.lower()


def test_help_for_compound_topic(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    out = d.dispatch("help <host> ping")
    assert "<host> ping" in out


def test_help_keeps_long_usage_parameter_groups_together(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    out = d.dispatch("help s1 table add")
    assert out.splitlines()[:3] == [
        "s1 table add <table>",
        "    match: <k>=<v>[,<k>=<v>...] action: <name>",
        "    [params: <k>=<v>[,<k>=<v>...]] [priority: <int>]",
    ]
    assert max(map(len, out.splitlines())) <= 60


@pytest.mark.parametrize(
    ("topic", "canonical"),
    [
        ("h1 ping", "<host> ping"),
        ("h2 ifconfig", "<host> ifconfig"),
        ("s1 table add", "<switch> table add"),
        ("s1 table default", "<switch> table default"),
        ("s1 table default set", "<switch> table default set"),
        ("s1 counter reset", "<switch> counter reset"),
    ],
)
def test_help_for_named_node(two_host_network: MagicMock, topic: str, canonical: str) -> None:
    d = CommandDispatcher(two_host_network)
    node = topic.split()[0]
    placeholder = canonical.split()[0]
    expected = d.dispatch(f"help {canonical}").replace(placeholder, node, 1)
    assert d.dispatch(f"help {topic}") == expected


@pytest.mark.parametrize("topic", ["nope", "nope ping", "h1 table add", "s1 table unknown"])
def test_help_for_unknown_topic_raises(two_host_network: MagicMock, topic: str) -> None:
    d = CommandDispatcher(two_host_network)
    with pytest.raises(CLIUsageError) as exc_info:
        d.dispatch(f"help {topic}")
    assert str(exc_info.value) == f"no help for {topic!r}"


def test_help_uses_top_level_command_when_a_node_has_the_same_name() -> None:
    network = _make_network(hosts={"topology": _make_host("topology", None, {})})
    d = CommandDispatcher(network)
    assert d.dispatch("help topology graph").startswith("topology graph ")
    with pytest.raises(CLIUsageError, match="no help for 'topology ping'"):
        d.dispatch("help topology ping")


def test_exit_raises_cliexit(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    with pytest.raises(CLIExit):
        d.dispatch("exit")


def test_quit_raises_cliexit(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    with pytest.raises(CLIExit):
        d.dispatch("quit")


# ---------------------------------------------------------------------------
# status / hosts / switches
# ---------------------------------------------------------------------------


def test_status_shows_running_state_and_counts(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    out = d.dispatch("status")
    assert "running" in out.lower()
    assert "True" in out
    assert "hosts:" in out
    assert "2" in out  # 2 hosts
    assert "switches:" in out
    assert "1" in out  # 1 switch
    assert "/tmp/p4net-logs" in out


def test_hosts_lists_each_host(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    assert d.dispatch("hosts").splitlines() == [
        "name  primary_ip   primary_ip6  interfaces",
        "h1    10.0.0.1/24  -            h1-eth0",
        "h2    10.0.0.2/24  -            h2-eth0",
    ]


def test_hosts_handles_no_hosts() -> None:
    d = CommandDispatcher(_make_network(hosts={}, switches={}))
    out = d.dispatch("hosts")
    assert "no hosts" in out


@pytest.mark.parametrize("cidr6", ["fd00::2/64", "2001:db8:1234:5678:9abc:def0:1234:1001/64"])
def test_hosts_renders_dual_stack_and_v6_only(cidr6: str) -> None:
    h1 = _make_host(
        "h1",
        "10.0.0.1",
        {"h1-eth0": "10.0.0.1/24"},
        primary_ip6="fd00::1",
        ifaces6={"h1-eth0": "fd00::1/64"},
    )
    h2 = _make_host(
        "h2",
        None,
        {"h2-eth0": None},
        primary_ip6=cidr6.split("/")[0],
        ifaces6={"h2-eth0": cidr6},
    )
    h3 = _make_host("h3", "10.0.0.3", {"h3-eth0": "10.0.0.3/24"})
    d = CommandDispatcher(_make_network(hosts={"h1": h1, "h2": h2, "h3": h3}))
    header, *rows = d.dispatch("hosts").splitlines()
    ip6_width = max(len("primary_ip6"), len(cidr6))
    assert header == f"name  primary_ip   {'primary_ip6':<{ip6_width}}  interfaces"
    assert rows == [
        f"h1    10.0.0.1/24  {'fd00::1/64':<{ip6_width}}  h1-eth0",
        f"h2    -            {cidr6:<{ip6_width}}  h2-eth0",
        f"h3    10.0.0.3/24  {'-':<{ip6_width}}  h3-eth0",
    ]


def test_switches_lists_each_switch(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    out = d.dispatch("switches")
    assert "s1" in out
    assert "127.0.0.1:50051" in out
    assert "12345" in out
    assert "/tmp/s1.log" in out


@pytest.mark.parametrize("external", [False, True])
def test_switch_cli_uses_runtime_port(
    two_host_network: MagicMock, external: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    two_host_network.external_controller = external
    two_host_network.switches["s1"].bmv2.thrift_port = 40331
    d = CommandDispatcher(two_host_network)
    run = MagicMock()
    monkeypatch.setattr(subprocess, "run", run)
    assert "40331" in d.dispatch("switches")
    assert "simple_switch_CLI" in d.dispatch("help s1 cli")
    assert d.dispatch("s1 cli") == ""
    run.assert_called_once_with(
        ["simple_switch_CLI", "--thrift-ip", "127.0.0.1", "--thrift-port", "40331"], check=True
    )


def test_switch_cli_errors(two_host_network: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    d = CommandDispatcher(two_host_network)
    run = MagicMock()
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(CLIUsageError, match="takes no arguments"):
        d.dispatch("s1 cli --thrift-port 9090")
    with pytest.raises(CLIUsageError, match="Thrift-enabled"):
        d.dispatch("s1 cli")
    run.assert_not_called()
    two_host_network.switches["s1"].bmv2.thrift_port = 40331
    run.side_effect = FileNotFoundError()
    with pytest.raises(CLIUsageError, match="Cannot launch simple_switch_CLI"):
        d.dispatch("s1 cli")
    run.side_effect = subprocess.CalledProcessError(2, "simple_switch_CLI")
    with pytest.raises(CLIUsageError, match="exited with status 2"):
        d.dispatch("s1 cli")


def test_switches_handles_no_switches() -> None:
    d = CommandDispatcher(_make_network(hosts={"h1": _make_host("h1", "10.0.0.1", {})}))
    out = d.dispatch("switches")
    assert "no switches" in out


def test_switches_shows_device_id_for_external_controller(two_host_network: MagicMock) -> None:
    two_host_network.external_controller = True
    two_host_network.switches["s1"].bmv2.device_id = 42
    dispatcher = CommandDispatcher(two_host_network)

    header, row = dispatcher.dispatch("switches").splitlines()
    assert header.split() == ["name", "grpc_addr", "device_id", "thrift_port", "pid", "log_file"]
    assert row.split() == ["s1", "127.0.0.1:50051", "42", "-", "12345", "/tmp/s1.log"]
    assert header.index("device_id") == row.index("42")


# ---------------------------------------------------------------------------
# pingall
# ---------------------------------------------------------------------------


def test_pingall_calls_network_with_default_args(two_host_network: MagicMock) -> None:
    two_host_network.pingall.return_value = {("h1", "h2"): True, ("h2", "h1"): False}
    d = CommandDispatcher(two_host_network)
    out = d.dispatch("pingall")
    two_host_network.pingall.assert_called_once_with(count=1, timeout=2.0)
    assert "h1" in out
    assert "h2" in out
    # Render: success cell '1' for h1->h2, failure cell 'X' for h2->h1.
    assert "1" in out
    assert "X" in out
    assert "1/2 succeeded" in out


def test_pingall_parses_count_and_timeout(two_host_network: MagicMock) -> None:
    two_host_network.pingall.return_value = {("h1", "h2"): True, ("h2", "h1"): True}
    d = CommandDispatcher(two_host_network)
    d.dispatch("pingall 3 2.5")
    two_host_network.pingall.assert_called_once_with(count=3, timeout=2.5)


@pytest.mark.parametrize("verb", ["pingall", "pingall6"])
def test_pingall_batches_progress_for_eligible_host_pairs(verb: str) -> None:
    hosts = {
        f"h{i}": _make_host(f"h{i}", f"10.0.0.{i}", {}, primary_ip6=f"fd00::{i}")
        for i in range(1, 6)
    }
    for host in hosts.values():
        host.ping.return_value = True
    hosts["unconfigured"] = _make_host("unconfigured", None, {})
    progress: list[str] = []
    result = CommandDispatcher(_make_network(hosts=hosts), on_progress=progress.append).dispatch(
        verb
    )

    assert progress == [
        "Pinging 20 host pairs...",
        "5/20 host pairs checked",
        "10/20 host pairs checked",
        "15/20 host pairs checked",
    ]
    assert ("unconfigured" in result) == (verb == "pingall")
    assert result.endswith("20/20 succeeded")
    hosts["unconfigured"].ping.assert_not_called()


@pytest.mark.parametrize("completed", [0, 1, 2])
def test_two_host_single_probe_shows_matrix_on_completion_or_interrupt(
    two_host_network: MagicMock, completed: int
) -> None:
    for i, host in enumerate(two_host_network.hosts.values()):
        if i < completed:
            host.ping.return_value = True
        else:
            host.ping.side_effect = KeyboardInterrupt
    progress: list[str] = []
    dispatcher = CommandDispatcher(two_host_network, on_progress=progress.append)
    if completed == 2:
        assert dispatcher.dispatch("pingall").endswith("2/2 succeeded")
        assert not progress
    else:
        with pytest.raises(KeyboardInterrupt):
            dispatcher.dispatch("pingall")
        checked, matrix = progress
        assert checked == f"{completed}/2 host pairs checked"
        assert matrix.count("?") == 2 - completed
        assert matrix.endswith(f"{completed}/{completed} succeeded")


def test_pingall_rejects_too_many_args(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    with pytest.raises(CLIUsageError, match="too many"):
        d.dispatch("pingall 1 2 3")


def test_pingall_rejects_non_numeric_count(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    with pytest.raises(CLIUsageError, match="count must be"):
        d.dispatch("pingall abc")


# ---------------------------------------------------------------------------
# <host> commands
# ---------------------------------------------------------------------------


def test_host_ping_with_host_name_resolves_primary_ip(
    two_host_network: MagicMock,
) -> None:
    two_host_network.hosts["h1"].ping.return_value = True
    d = CommandDispatcher(two_host_network)
    out = d.dispatch("h1 ping h2")
    assert out == "OK"
    args, kwargs = two_host_network.hosts["h1"].ping.call_args
    # First positional must be the RunningHost instance for h2 (not the string).
    assert args[0] is two_host_network.hosts["h2"]
    assert kwargs == {"count": 1, "timeout": 2.0}


def test_host_ping_with_ip_literal(two_host_network: MagicMock) -> None:
    two_host_network.hosts["h1"].ping.return_value = False
    d = CommandDispatcher(two_host_network)
    out = d.dispatch("h1 ping 8.8.8.8 2 1.5")
    assert out == "FAIL"
    args, kwargs = two_host_network.hosts["h1"].ping.call_args
    assert args[0] == "8.8.8.8"
    assert kwargs == {"count": 2, "timeout": 1.5}


def test_host_ping_missing_target(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    with pytest.raises(CLIUsageError, match="missing target"):
        d.dispatch("h1 ping")


def test_host_ping_target_without_primary_ip() -> None:
    h1 = _make_host("h1", "10.0.0.1", {"h1-eth0": "10.0.0.1/24"})
    h2 = _make_host("h2", None, {"h2-eth0": None})
    d = CommandDispatcher(_make_network(hosts={"h1": h1, "h2": h2}))
    with pytest.raises(CLIUsageError, match="no primary IP"):
        d.dispatch("h1 ping h2")


def test_host_ping6_with_literal_target() -> None:
    h1 = _make_host(
        "h1",
        "10.0.0.1",
        {"h1-eth0": "10.0.0.1/24"},
        primary_ip6="fd00::1",
        ifaces6={"h1-eth0": "fd00::1/64"},
    )
    h1.ping.return_value = True
    d = CommandDispatcher(_make_network(hosts={"h1": h1}))
    out = d.dispatch("h1 ping6 fd00::ff")
    assert out == "OK"
    args, kwargs = h1.ping.call_args
    assert args[0] == "fd00::ff"
    assert kwargs == {"count": 1, "timeout": 2.0, "force_ipv6": True}


def test_host_ping6_resolves_host_to_ip6() -> None:
    h1 = _make_host(
        "h1",
        "10.0.0.1",
        {"h1-eth0": "10.0.0.1/24"},
        primary_ip6="fd00::1",
        ifaces6={"h1-eth0": "fd00::1/64"},
    )
    h2 = _make_host(
        "h2",
        "10.0.0.2",
        {"h2-eth0": "10.0.0.2/24"},
        primary_ip6="fd00::2",
        ifaces6={"h2-eth0": "fd00::2/64"},
    )
    h1.ping.return_value = True
    d = CommandDispatcher(_make_network(hosts={"h1": h1, "h2": h2}))
    out = d.dispatch("h1 ping6 h2")
    assert out == "OK"
    args, kwargs = h1.ping.call_args
    assert args[0] == "fd00::2"
    assert kwargs["force_ipv6"] is True


def test_host_ping6_missing_target() -> None:
    h1 = _make_host("h1", "10.0.0.1", {"h1-eth0": "10.0.0.1/24"})
    d = CommandDispatcher(_make_network(hosts={"h1": h1}))
    with pytest.raises(CLIUsageError, match="missing target"):
        d.dispatch("h1 ping6")


def test_host_ping6_host_without_ip6() -> None:
    h1 = _make_host("h1", "10.0.0.1", {"h1-eth0": "10.0.0.1/24"})
    h2 = _make_host("h2", "10.0.0.2", {"h2-eth0": "10.0.0.2/24"})
    d = CommandDispatcher(_make_network(hosts={"h1": h1, "h2": h2}))
    with pytest.raises(CLIUsageError, match="no primary IPv6"):
        d.dispatch("h1 ping6 h2")


def test_host_cmd_renders_stdout(two_host_network: MagicMock) -> None:
    two_host_network.hosts["h1"].exec.return_value = subprocess.CompletedProcess(
        args=[], returncode=0, stdout=b"hello\n", stderr=b""
    )
    d = CommandDispatcher(two_host_network)
    out = d.dispatch("h1 cmd echo hi")
    assert out == "hello"
    argv, _ = two_host_network.hosts["h1"].exec.call_args
    assert argv[0] == ["echo", "hi"]


def test_host_cmd_quoted_argv_preserved(two_host_network: MagicMock) -> None:
    two_host_network.hosts["h1"].exec.return_value = subprocess.CompletedProcess(
        args=[], returncode=0, stdout=b"a b\n", stderr=b""
    )
    d = CommandDispatcher(two_host_network)
    d.dispatch('h1 cmd echo "a b"')
    argv, _ = two_host_network.hosts["h1"].exec.call_args
    assert argv[0] == ["echo", "a b"]


def test_host_cmd_renders_stderr_with_prefix(two_host_network: MagicMock) -> None:
    two_host_network.hosts["h1"].exec.return_value = subprocess.CompletedProcess(
        args=[], returncode=0, stdout=b"", stderr=b"warn line\n"
    )
    d = CommandDispatcher(two_host_network)
    out = d.dispatch("h1 cmd noisy")
    assert out == "[stderr] warn line"


def test_host_cmd_appends_exit_code_when_nonzero(two_host_network: MagicMock) -> None:
    two_host_network.hosts["h1"].exec.return_value = subprocess.CompletedProcess(
        args=[], returncode=2, stdout=b"out\n", stderr=b"err\n"
    )
    d = CommandDispatcher(two_host_network)
    out = d.dispatch("h1 cmd false")
    assert "out" in out
    assert "[stderr] err" in out
    assert "[exit 2]" in out


def test_host_cmd_missing_argv(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    with pytest.raises(CLIUsageError, match="missing argv"):
        d.dispatch("h1 cmd")


def test_host_ifconfig_runs_ip_br_addr(two_host_network: MagicMock) -> None:
    two_host_network.hosts["h1"].exec.return_value = subprocess.CompletedProcess(
        args=[], returncode=0, stdout=b"lo UNKNOWN ...\n", stderr=b""
    )
    d = CommandDispatcher(two_host_network)
    out = d.dispatch("h1 ifconfig")
    assert "lo" in out
    argv, _ = two_host_network.hosts["h1"].exec.call_args
    assert argv[0] == ["ip", "-br", "addr"]


def test_host_ifconfig_rejects_extra_args(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    with pytest.raises(CLIUsageError, match="takes no arguments"):
        d.dispatch("h1 ifconfig extra")


def test_host_unknown_verb(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    with pytest.raises(CLIUsageError, match="unknown verb"):
        d.dispatch("h1 fly")


def test_host_missing_verb(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    with pytest.raises(CLIUsageError, match="missing verb"):
        d.dispatch("h1")


# ---------------------------------------------------------------------------
# Color OFF / ON
# ---------------------------------------------------------------------------


def test_color_off_yields_no_ansi(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network, color=False)
    out = d.dispatch("status")
    assert "\x1b[" not in out


def test_color_on_uses_ansi(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network, color=True)
    out = d.dispatch("status")
    assert "\x1b[" in out


# ---------------------------------------------------------------------------
# Properties for the completer
# ---------------------------------------------------------------------------


def test_command_names_lists_top_level(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    cmds = d.command_names
    assert "help" in cmds
    assert "pingall" in cmds


def test_host_and_switch_names(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    assert d.host_names == ["h1", "h2"]
    assert d.switch_names == ["s1"]


def test_status_handles_log_dir_unavailable() -> None:
    """When `network.log_dir` raises (pre-start), status renders gracefully."""

    class _FailingLogDir(MagicMock):
        @property
        def log_dir(self) -> Any:  # type: ignore[override]
            raise RuntimeError("not yet allocated")

    n = _FailingLogDir(spec=Network)
    n.hosts = {}
    n.switches = {}
    n.is_running = False
    d = CommandDispatcher(n)
    out = d.dispatch("status")
    assert "not allocated" in out


# ---------------------------------------------------------------------------
# pingall6 + <host> xterm
# ---------------------------------------------------------------------------


def test_pingall6_renders_matrix() -> None:
    h1 = _make_host(
        "h1",
        "10.0.0.1",
        {"h1-eth0": "10.0.0.1/24"},
        primary_ip6="fd00::1",
        ifaces6={"h1-eth0": "fd00::1/64"},
    )
    h2 = _make_host(
        "h2",
        "10.0.0.2",
        {"h2-eth0": "10.0.0.2/24"},
        primary_ip6="fd00::2",
        ifaces6={"h2-eth0": "fd00::2/64"},
    )
    net = _make_network(hosts={"h1": h1, "h2": h2})
    net.pingall6 = MagicMock(return_value={("h1", "h2"): True, ("h2", "h1"): True})
    d = CommandDispatcher(net)
    out = d.dispatch("pingall6 2 1.0")
    net.pingall6.assert_called_once_with(count=2, timeout=1.0)
    assert "h1" in out
    assert "h2" in out
    assert "2/2 succeeded" in out


def test_pingall6_empty_returns_placeholder() -> None:
    h1 = _make_host("h1", "10.0.0.1", {"h1-eth0": "10.0.0.1/24"})
    net = _make_network(hosts={"h1": h1})
    d = CommandDispatcher(net)
    out = d.dispatch("pingall6")
    assert out == "(no IPv6-equipped hosts in topology)"


def test_host_xterm_renders_pid(two_host_network: MagicMock) -> None:
    fake_proc = MagicMock()
    fake_proc.pid = 4242
    two_host_network.xterm = MagicMock(return_value=fake_proc)
    d = CommandDispatcher(two_host_network)
    out = d.dispatch("h1 xterm")
    two_host_network.xterm.assert_called_once_with("h1")
    assert out == "xterm spawned (pid=4242)"


def test_host_xterm_renders_error_on_exception(two_host_network: MagicMock) -> None:
    two_host_network.xterm = MagicMock(side_effect=RuntimeError("DISPLAY missing"))
    d = CommandDispatcher(two_host_network)
    out = d.dispatch("h1 xterm")
    assert out.startswith("error: RuntimeError:")


def test_host_xterm_rejects_arguments(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    with pytest.raises(CLIUsageError, match="takes no arguments"):
        d.dispatch("h1 xterm extra")


# ---------------------------------------------------------------------------
# topology graph
# ---------------------------------------------------------------------------


def test_topology_graph_no_path_prints_dot(two_host_network: MagicMock) -> None:
    fake_topo = MagicMock()
    fake_topo.to_graphviz = MagicMock(return_value="digraph p4net {\n}\n")
    two_host_network.topology = fake_topo
    d = CommandDispatcher(two_host_network)
    out = d.dispatch("topology graph")
    fake_topo.to_graphviz.assert_called_once_with(layout="LR")
    assert out.startswith("digraph p4net")


def test_topology_graph_format_dot_writes_file(two_host_network: MagicMock, tmp_path: Path) -> None:
    fake_topo = MagicMock()
    two_host_network.topology = fake_topo
    out_path = tmp_path / "g.dot"
    d = CommandDispatcher(two_host_network)
    out = d.dispatch(f"topology graph {out_path} format=dot")
    fake_topo.render_graphviz.assert_called_once_with(out_path, layout="LR", format="dot")
    assert out == str(out_path.resolve())


def test_topology_graph_default_format_is_png(two_host_network: MagicMock, tmp_path: Path) -> None:
    fake_topo = MagicMock()
    two_host_network.topology = fake_topo
    out_path = tmp_path / "g.png"
    d = CommandDispatcher(two_host_network)
    d.dispatch(f"topology graph {out_path}")
    fake_topo.render_graphviz.assert_called_once_with(out_path, layout="LR", format="png")


def test_topology_graph_layout_kwarg(two_host_network: MagicMock) -> None:
    fake_topo = MagicMock()
    fake_topo.to_graphviz = MagicMock(return_value="digraph p4net {\n}\n")
    two_host_network.topology = fake_topo
    d = CommandDispatcher(two_host_network)
    d.dispatch("topology graph layout=TB")
    fake_topo.to_graphviz.assert_called_once_with(layout="TB")


def test_topology_graph_unknown_option(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    with pytest.raises(CLIUsageError, match="unknown option"):
        d.dispatch("topology graph nope=42")


def test_topology_graph_render_failure_renders_error(
    two_host_network: MagicMock, tmp_path: Path
) -> None:
    fake_topo = MagicMock()
    fake_topo.render_graphviz = MagicMock(side_effect=RuntimeError("dot died"))
    two_host_network.topology = fake_topo
    d = CommandDispatcher(two_host_network)
    out = d.dispatch(f"topology graph {tmp_path / 'g.png'}")
    assert out.startswith("error: RuntimeError:")


def test_topology_graph_validates_before_rendering() -> None:
    """A malformed topology surfaces validate()'s error instead of dumping DOT."""
    from p4net.topo import Link, LinkEndpoint, Topology
    from p4net.topo.exceptions import TopologyError

    real_topo = Topology()
    real_topo.add_host("h1")
    real_topo.add_switch("s1", Path("p.p4"))
    # Bypass add_link's validation: append a Link that references a node
    # which does not exist. validate() should catch the dangling endpoint.
    real_topo._links.append(  # type: ignore[attr-defined]
        Link(a=LinkEndpoint(node="h1"), b=LinkEndpoint(node="ghost"))
    )
    with pytest.raises(TopologyError):
        real_topo.validate()
    # Confirm via the dispatcher that the error is rendered, not the DOT.
    net = _make_network(hosts={"h1": _make_host("h1", "10.0.0.1", {})})
    net.topology = real_topo
    d = CommandDispatcher(net)
    out = d.dispatch("topology graph")
    assert out.startswith("error: TopologyError:")
    assert "ghost" in out
    assert "digraph" not in out


def test_topology_unknown_subverb(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    with pytest.raises(CLIUsageError, match="unknown sub-verb"):
        d.dispatch("topology bogus")


def test_topology_missing_subverb(two_host_network: MagicMock) -> None:
    d = CommandDispatcher(two_host_network)
    with pytest.raises(CLIUsageError, match="missing sub-verb"):
        d.dispatch("topology")


@pytest.mark.parametrize("command", ["h1 ping h2", "h1 ping6 h2", "pingall", "pingall6"])
@pytest.mark.parametrize(
    "arguments,error",
    [
        ("0", "positive integer"),
        ("-1", "positive integer"),
        ("1 -0.25", "finite non-negative"),
        ("1 nan", "finite non-negative"),
        ("1 NaN", "finite non-negative"),
        ("1 inf", "finite non-negative"),
        ("1 -Infinity", "finite non-negative"),
        ("1 1e309", "finite non-negative"),
        ("2147484 0", "maximum ping wait"),
        ("1 2147482.25", "maximum ping wait"),
        ("2 1073741.1", "maximum ping wait"),
        ("2 1e308", "maximum ping wait"),
        ("abc", "count must be an integer"),
        ("1 xyz", "timeout must be a number"),
        ("1 2 3", "too many arguments"),
    ],
)
def test_ping_commands_reject_invalid_numbers_before_backend(
    two_host_network: MagicMock, command: str, arguments: str, error: str
) -> None:
    for name, host in two_host_network.hosts.items():
        host.primary_ip6 = "fd00::1" if name == "h1" else "fd00::2"
    with pytest.raises(CLIUsageError, match=error) as raised:
        CommandDispatcher(two_host_network).dispatch(f"{command} {arguments}")
    label = " ".join(command.split()[:2]) if command.startswith("h1 ") else command
    assert str(raised.value).startswith(label + ":")
    two_host_network.pingall.assert_not_called()
    two_host_network.pingall6.assert_not_called()
    for host in two_host_network.hosts.values():
        host.ping.assert_not_called()


@pytest.mark.parametrize("command", ["h1 ping h2", "h1 ping6 h2", "pingall", "pingall6"])
@pytest.mark.parametrize(
    "arguments,count,timeout",
    [
        ("1 0", 1, 0.0),
        ("2 0.25", 2, 0.25),
        ("3 1e-3", 3, 0.001),
        ("1 2147482", 1, 2147482.0),
        ("2147483 0", 2147483, 0.0),
    ],
)
def test_ping_commands_preserve_valid_numbers(
    two_host_network: MagicMock, command: str, arguments: str, count: int, timeout: float
) -> None:
    for name, host in two_host_network.hosts.items():
        host.primary_ip6 = "fd00::1" if name == "h1" else "fd00::2"
        host.ping.return_value = True
    results = {("h1", "h2"): True, ("h2", "h1"): True}
    two_host_network.pingall.return_value = results
    two_host_network.pingall6.return_value = results
    output = CommandDispatcher(two_host_network).dispatch(f"{command} {arguments}")
    if command == "h1 ping h2":
        two_host_network.hosts["h1"].ping.assert_called_once_with(
            two_host_network.hosts["h2"], count=count, timeout=timeout
        )
        assert output == "OK"
    elif command == "h1 ping6 h2":
        two_host_network.hosts["h1"].ping.assert_called_once_with(
            "fd00::2", count=count, timeout=timeout, force_ipv6=True
        )
        assert output == "OK"
    else:
        getattr(two_host_network, command).assert_called_once_with(count=count, timeout=timeout)
        assert "2/2 succeeded" in output


@pytest.mark.parametrize("command", ["pingall 0", "pingall6 1 nan"])
def test_ping_argument_errors_are_reported_without_eligible_hosts(command: str) -> None:
    network = _make_network()
    with pytest.raises(CLIUsageError):
        CommandDispatcher(network).dispatch(command)
    network.pingall.assert_not_called()
    network.pingall6.assert_not_called()
