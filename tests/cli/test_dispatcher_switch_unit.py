"""Unit tests for `CommandDispatcher` switch verbs (table/counter/mcast/log)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, call, patch

import pytest
from p4.config.v1 import p4info_pb2

import p4net.control  # ensures protobuf python-impl env var is set  # noqa: F401
from p4net.cli import CommandDispatcher
from p4net.cli.exceptions import CLIUsageError
from p4net.control import P4InfoIndex, P4RuntimeClient, P4RuntimeError
from p4net.network import Network


def _build_p4info() -> p4info_pb2.P4Info:
    p = p4info_pb2.P4Info()
    a_no = p.actions.add()
    a_no.preamble.id = 1001
    a_no.preamble.name = "NoAction"
    a_set = p.actions.add()
    a_set.preamble.id = 1002
    a_set.preamble.name = "MyIngress.set_egress_port"
    pa = a_set.params.add()
    pa.id = 1
    pa.name = "port"
    pa.bitwidth = 9
    t_lpm = p.tables.add()
    t_lpm.preamble.id = 2001
    t_lpm.preamble.name = "MyIngress.ipv4_lpm"
    mf = t_lpm.match_fields.add()
    mf.id = 1
    mf.name = "hdr.ipv4.dstAddr"
    mf.bitwidth = 32
    mf.match_type = p4info_pb2.MatchField.LPM
    t_lpm.action_refs.add().id = 1001
    t_lpm.action_refs.add().id = 1002
    return p


def _make_switch(grpc: str = "127.0.0.1:50051") -> MagicMock:
    sw = MagicMock(name="RunningSwitch-s1")
    bmv2 = MagicMock()
    bmv2.grpc_address = grpc
    bmv2.pid = 12345
    bmv2.log_file = Path("/tmp/s1.log")
    sw.bmv2 = bmv2
    sw.client = MagicMock()
    sw.client.index = P4InfoIndex(_build_p4info())
    return sw


@pytest.fixture
def network() -> MagicMock:
    n = MagicMock(spec=Network)
    n.hosts = {}
    n.switches = {"s1": _make_switch()}
    n.is_running = True
    n.external_controller = False
    n.log_dir = Path("/tmp/p4net")
    n.host = lambda name: n.hosts[name]
    n.switch = lambda name: n.switches[name]
    return n


# ---------------------------------------------------------------------------
# log
# ---------------------------------------------------------------------------


def test_switch_log(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    out = d.dispatch("s1 log")
    assert out == "/tmp/s1.log"


def test_switch_log_no_args(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="takes no arguments"):
        d.dispatch("s1 log extra")


@pytest.mark.parametrize(
    "command", ["table list", "table default show t", "counter c", "mcast list", "packet listen"]
)
def test_external_controller_switch_commands_require_managed_client(
    network: MagicMock, command: str
) -> None:
    network.external_controller = True
    dispatcher = CommandDispatcher(network)
    assert dispatcher.dispatch("s1 log") == "/tmp/s1.log"
    with pytest.raises(CLIUsageError, match="Use the external controller"):
        dispatcher.dispatch(f"s1 {command}")


# ---------------------------------------------------------------------------
# table list / dump
# ---------------------------------------------------------------------------


def test_switch_table_list(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    out = d.dispatch("s1 table list")
    assert "MyIngress.ipv4_lpm" in out
    assert "lpm" in out
    assert "hdr.ipv4.dstAddr" in out


def test_switch_table_dump_empty(network: MagicMock) -> None:
    network.switches["s1"].client.list_table_entries = MagicMock(return_value=[])
    d = CommandDispatcher(network)
    out = d.dispatch("s1 table dump MyIngress.ipv4_lpm")
    assert out == "(table 'MyIngress.ipv4_lpm' is empty)"


def test_switch_table_dump_renders_entry(network: MagicMock) -> None:
    network.switches["s1"].client.list_table_entries = MagicMock(
        return_value=[
            {
                "table": "MyIngress.ipv4_lpm",
                "match": {"hdr.ipv4.dstAddr": (b"\x0a\x00\x00\x00", 24)},
                "action": "MyIngress.set_egress_port",
                "params": {"port": b"\x02"},
                "priority": None,
            }
        ]
    )
    d = CommandDispatcher(network)
    out = d.dispatch("s1 table dump MyIngress.ipv4_lpm")
    assert out.splitlines() == [
        "MyIngress.ipv4_lpm (1 entry)",
        "#0",
        "  match:    hdr.ipv4.dstAddr=10.0.0.0/24",
        "  action:   MyIngress.set_egress_port",
        "  params:   port=2",
    ]


def test_table_dump_aligns_multiple_fields_and_separates_entries(network: MagicMock) -> None:
    p4info = _build_p4info()
    field = p4info.tables[0].match_fields.add()
    field.id = 2
    field.name = "hdr.ipv4.protocol"
    field.bitwidth = 8
    field.match_type = p4info_pb2.MatchField.TERNARY
    param = p4info.actions[1].params.add()
    param.id = 2
    param.name = "queue"
    param.bitwidth = 8
    client = network.switches["s1"].client
    client.index = P4InfoIndex(p4info)
    client.list_table_entries.return_value = [
        {
            "table": "MyIngress.ipv4_lpm",
            "match": {
                "hdr.ipv4.dstAddr": (b"\x0a\x00\x00\x00", 24),
                "hdr.ipv4.protocol": (b"\x06", b"\xff"),
            },
            "action": "MyIngress.set_egress_port",
            "params": {"port": b"\x02", "queue": b"\x03"},
            "priority": 17,
        },
        {"table": "MyIngress.ipv4_lpm", "match": {}, "action": "NoAction"},
    ]
    out = CommandDispatcher(network).dispatch("s1 table dump MyIngress.ipv4_lpm")
    assert out.splitlines() == [
        "MyIngress.ipv4_lpm (2 entries)",
        "#0",
        "  match:    hdr.ipv4.dstAddr=10.0.0.0/24",
        "            hdr.ipv4.protocol=6&255",
        "  action:   MyIngress.set_egress_port",
        "  params:   port=2",
        "            queue=3",
        "  priority: 17",
        "",
        "#1",
        "  match:    (no fields)",
        "  action:   NoAction",
    ]


def _build_p4info_with_port_width(port_bitwidth: int) -> p4info_pb2.P4Info:
    """Variant of `_build_p4info` whose ``set_egress_port`` action's
    ``port`` parameter has the requested bitwidth."""
    p = p4info_pb2.P4Info()
    a_no = p.actions.add()
    a_no.preamble.id = 1001
    a_no.preamble.name = "NoAction"
    a_set = p.actions.add()
    a_set.preamble.id = 1002
    a_set.preamble.name = "MyIngress.set_egress_port"
    pa = a_set.params.add()
    pa.id = 1
    pa.name = "port"
    pa.bitwidth = port_bitwidth
    t_lpm = p.tables.add()
    t_lpm.preamble.id = 2001
    t_lpm.preamble.name = "MyIngress.ipv4_lpm"
    mf = t_lpm.match_fields.add()
    mf.id = 1
    mf.name = "hdr.ipv4.dstAddr"
    mf.bitwidth = 32
    mf.match_type = p4info_pb2.MatchField.LPM
    t_lpm.action_refs.add().id = 1001
    t_lpm.action_refs.add().id = 1002
    return p


def test_table_dump_uses_per_switch_action_param_widths() -> None:
    """Two switches share an action name with different param widths.

    Each switch's table dump must decode the action params with that
    switch's own ``P4InfoIndex`` — never the other's.
    """
    sw_a = MagicMock(name="RunningSwitch-sa")
    sw_a.client = MagicMock()
    sw_a.client.index = P4InfoIndex(_build_p4info_with_port_width(9))
    sw_a.client.list_table_entries = MagicMock(
        return_value=[
            {
                "table": "MyIngress.ipv4_lpm",
                "match": {"hdr.ipv4.dstAddr": (b"\x0a\x00\x00\x01", 32)},
                "action": "MyIngress.set_egress_port",
                # 9-bit field, value 5 -> b"\x00\x05" canonicalised to b"\x05".
                "params": {"port": b"\x05"},
                "priority": None,
            }
        ]
    )
    sw_b = MagicMock(name="RunningSwitch-sb")
    sw_b.client = MagicMock()
    sw_b.client.index = P4InfoIndex(_build_p4info_with_port_width(32))
    sw_b.client.list_table_entries = MagicMock(
        return_value=[
            {
                "table": "MyIngress.ipv4_lpm",
                "match": {"hdr.ipv4.dstAddr": (b"\x0a\x00\x00\x02", 32)},
                "action": "MyIngress.set_egress_port",
                "params": {"port": b"\x05"},
                "priority": None,
            }
        ]
    )
    n = MagicMock(spec=Network)
    n.hosts = {}
    n.switches = {"sa": sw_a, "sb": sw_b}
    n.is_running = True
    n.external_controller = False
    n.log_dir = Path("/tmp/p4net")
    n.host = lambda name: n.hosts[name]
    n.switch = lambda name: n.switches[name]

    d = CommandDispatcher(n)
    out_a = d.dispatch("sa table dump MyIngress.ipv4_lpm")
    out_b = d.dispatch("sb table dump MyIngress.ipv4_lpm")
    assert "  params:   port=5" in out_a.splitlines()
    assert "  params:   port=0.0.0.5" in out_b.splitlines()
    assert d.dispatch("sa table dump MyIngress.ipv4_lpm") == out_a


def test_switch_table_dump_decode_failure_falls_back(network: MagicMock) -> None:
    """If decoding fails, include the original value on its field's line."""
    network.switches["s1"].client.list_table_entries = MagicMock(
        return_value=[
            {
                "table": "MyIngress.ipv4_lpm",
                # Wrong shape for LPM (bytes instead of (bytes, plen)) -> raises.
                "match": {"hdr.ipv4.dstAddr": b"\x0a\x00\x00\x00"},
                "action": "NoAction",
                "params": {"opaque": b"\x01"},
                "priority": None,
            }
        ]
    )
    d = CommandDispatcher(network)
    out = d.dispatch("s1 table dump MyIngress.ipv4_lpm")
    assert f"  match:    hdr.ipv4.dstAddr={bytes([10, 0, 0, 0])!r}" in out.splitlines()
    assert "  params:   opaque=b'\\x01'" in out.splitlines()


# ---------------------------------------------------------------------------
# table add
# ---------------------------------------------------------------------------


def test_table_add_full_form(network: MagicMock) -> None:
    sw = network.switches["s1"]
    sw.client.insert_table_entry = MagicMock(return_value=None)
    d = CommandDispatcher(network)
    out = d.dispatch(
        "s1 table add MyIngress.ipv4_lpm "
        "match: hdr.ipv4.dstAddr=10.0.0.0/24 "
        "action: MyIngress.set_egress_port "
        "params: port=2"
    )
    assert out == "ok"
    args, _ = sw.client.insert_table_entry.call_args
    assert args[0] == "MyIngress.ipv4_lpm"
    assert args[1] == {"hdr.ipv4.dstAddr": "10.0.0.0/24"}
    assert args[2] == "MyIngress.set_egress_port"
    assert args[3] == {"port": "2"}


def test_table_add_with_priority(network: MagicMock) -> None:
    sw = network.switches["s1"]
    sw.client.insert_table_entry = MagicMock(return_value=None)
    d = CommandDispatcher(network)
    d.dispatch(
        "s1 table add MyIngress.ipv4_lpm "
        "match: hdr.ipv4.dstAddr=10.0.0.0/24 "
        "action: NoAction priority: 100"
    )
    _, kwargs = sw.client.insert_table_entry.call_args
    assert kwargs == {"priority": 100}


def test_table_add_without_action_raises(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="'action:' section is required"):
        d.dispatch("s1 table add MyIngress.ipv4_lpm match: a=1")


def test_table_add_without_match_raises(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="'match:' section is required"):
        d.dispatch("s1 table add MyIngress.ipv4_lpm action: NoAction")


def test_table_add_unknown_section_raises(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="unknown section marker"):
        d.dispatch("s1 table add MyIngress.ipv4_lpm match: a=1 action: NoAction nope: bad")


def test_table_add_renders_client_error(network: MagicMock) -> None:
    sw = network.switches["s1"]
    sw.client.insert_table_entry = MagicMock(side_effect=RuntimeError("boom"))
    d = CommandDispatcher(network)
    out = d.dispatch("s1 table add MyIngress.ipv4_lpm match: a=1 action: NoAction")
    assert "error:" in out
    assert "boom" in out


def test_table_add_multiple_match_pairs(network: MagicMock) -> None:
    sw = network.switches["s1"]
    sw.client.insert_table_entry = MagicMock(return_value=None)
    d = CommandDispatcher(network)
    d.dispatch(
        "s1 table add MyIngress.ipv4_lpm "
        "match: hdr.eth.src=00:11:22:33:44:55,hdr.eth.dst=aa:bb:cc:dd:ee:ff "
        "action: NoAction"
    )
    args, _ = sw.client.insert_table_entry.call_args
    assert args[1] == {
        "hdr.eth.src": "00:11:22:33:44:55",
        "hdr.eth.dst": "aa:bb:cc:dd:ee:ff",
    }


def _match_client(network: MagicMock, fields: list[tuple[str, int, int]]) -> P4RuntimeClient:
    info = _build_p4info()
    table = info.tables[0]
    table.preamble.name = "MyIngress.l2_match"
    del table.match_fields[:]
    for i, (name, kind, width) in enumerate(fields, 1):
        field = table.match_fields.add()
        field.id, field.name, field.match_type, field.bitwidth = i, name, kind, width
    client = P4RuntimeClient("127.0.0.1:50051", device_id=0)
    client._index = P4InfoIndex(info)
    client._connected = True
    client._stub = MagicMock()
    network.switches["s1"].client = client
    return client


@pytest.mark.parametrize("operation", ["add", "del"])
@pytest.mark.parametrize("separator", [" ", ",", ", "])
def test_typed_match_values_build_requests(
    network: MagicMock, operation: str, separator: str
) -> None:
    client = _match_client(
        network,
        [
            ("dst", p4info_pb2.MatchField.EXACT, 48),
            ("src", p4info_pb2.MatchField.TERNARY, 48),
            ("type", p4info_pb2.MatchField.RANGE, 16),
        ],
    )
    match = separator.join(
        [
            "dst=00:00:00:00:00:02",
            "src=00:11:22:00:00:00&&&ff:ff:ff:00:00:00",
            "type=0x0800..0x08ff",
        ]
    )
    action = " action: NoAction" if operation == "add" else ""
    result = CommandDispatcher(network).dispatch(
        f"s1 table {operation} MyIngress.l2_match match: {match}{action} priority: 10"
    )
    assert result == "ok"
    request = client._stub.Write.call_args.args[0]
    entry = request.updates[0].entity.table_entry
    assert entry.priority == 10
    exact, ternary, range_match = entry.match
    assert exact.exact.value == b"\x02"
    assert ternary.ternary.value == bytes.fromhex("1122000000")
    assert ternary.ternary.mask == bytes.fromhex("ffffff000000")
    assert range_match.range.low == b"\x08\x00"
    assert range_match.range.high == b"\x08\xff"


@pytest.mark.parametrize(
    "kind,value",
    [
        (p4info_pb2.MatchField.TERNARY, "1"),
        (p4info_pb2.MatchField.TERNARY, "1&&&"),
        (p4info_pb2.MatchField.TERNARY, "&&&1"),
        (p4info_pb2.MatchField.TERNARY, "1&&&2&&&3"),
        (p4info_pb2.MatchField.TERNARY, "1&2"),
        (p4info_pb2.MatchField.RANGE, "1"),
        (p4info_pb2.MatchField.RANGE, "1.."),
        (p4info_pb2.MatchField.RANGE, "..2"),
        (p4info_pb2.MatchField.RANGE, "1..2..3"),
        (p4info_pb2.MatchField.RANGE, "1-2"),
    ],
)
def test_malformed_typed_match_values_fail_before_rpc(
    network: MagicMock, kind: int, value: str
) -> None:
    client = _match_client(network, [("key", kind, 16)])
    with pytest.raises(CLIUsageError, match="key"):
        CommandDispatcher(network).dispatch(
            f"s1 table add MyIngress.l2_match match: key={value} action: NoAction priority: 10"
        )
    client._stub.Write.assert_not_called()


@pytest.mark.parametrize(
    "kind,value",
    [
        (p4info_pb2.MatchField.TERNARY, "1&&&65536"),
        (p4info_pb2.MatchField.RANGE, "0..65536"),
        (p4info_pb2.MatchField.RANGE, "bad..10"),
    ],
)
def test_typed_match_values_use_encoder_validation(
    network: MagicMock, kind: int, value: str
) -> None:
    client = _match_client(network, [("key", kind, 16)])
    result = CommandDispatcher(network).dispatch(
        f"s1 table add MyIngress.l2_match match: key={value} action: NoAction priority: 10"
    )
    assert result.startswith("error: EncodingError:")
    assert "2-tuple" not in result
    client._stub.Write.assert_not_called()


@pytest.mark.parametrize(
    "kind,value",
    [
        (p4info_pb2.MatchField.TERNARY, "fd00::&&&ffff:ffff::"),
        (p4info_pb2.MatchField.RANGE, "fd00::..fd01::"),
    ],
)
def test_typed_ipv6_values_ending_in_colons(network: MagicMock, kind: int, value: str) -> None:
    client = _match_client(network, [("addr", kind, 128)])
    result = CommandDispatcher(network).dispatch(
        f"s1 table add MyIngress.l2_match match: addr={value} action: NoAction priority: 10"
    )
    assert result == "ok"
    entry = client._stub.Write.call_args.args[0].updates[0].entity.table_entry
    assert entry.match[0].WhichOneof("field_match_type") == (
        "ternary" if kind == p4info_pb2.MatchField.TERNARY else "range"
    )


def test_typed_match_uses_target_switch_schema(network: MagicMock) -> None:
    first = _match_client(network, [("key", p4info_pb2.MatchField.TERNARY, 16)])
    network.switches["s2"] = network.switches["s1"]
    network.switches["s1"] = _make_switch()
    second = _match_client(network, [("key", p4info_pb2.MatchField.RANGE, 16)])
    d = CommandDispatcher(network)
    assert (
        d.dispatch(
            "s2 table add MyIngress.l2_match match: key=0x1000&&&0xff00 "
            "action: NoAction priority: 10"
        )
        == "ok"
    )
    assert (
        d.dispatch(
            "s1 table add MyIngress.l2_match match: key=100..200 action: NoAction priority: 10"
        )
        == "ok"
    )
    first_match = first._stub.Write.call_args.args[0].updates[0].entity.table_entry.match[0]
    second_match = second._stub.Write.call_args.args[0].updates[0].entity.table_entry.match[0]
    assert first_match.WhichOneof("field_match_type") == "ternary"
    assert second_match.WhichOneof("field_match_type") == "range"


def test_zero_ternary_mask_is_encoded_as_wildcard(network: MagicMock) -> None:
    client = _match_client(network, [("key", p4info_pb2.MatchField.TERNARY, 16)])
    result = CommandDispatcher(network).dispatch(
        "s1 table add MyIngress.l2_match match: key=0&&&0 action: NoAction priority: 10"
    )
    assert result == "ok"
    assert not client._stub.Write.call_args.args[0].updates[0].entity.table_entry.match


@pytest.mark.parametrize(
    "kind,value",
    [
        (p4info_pb2.MatchField.TERNARY, "0x1200 &&& 0xff00"),
        (p4info_pb2.MatchField.RANGE, "100 .. 200"),
    ],
)
def test_quoted_typed_match_values(network: MagicMock, kind: int, value: str) -> None:
    client = _match_client(network, [("key", kind, 16)])
    result = CommandDispatcher(network).dispatch(
        f"s1 table add MyIngress.l2_match match: key='{value}' action: NoAction priority: 10"
    )
    assert result == "ok"
    client._stub.Write.assert_called_once()


def test_malformed_range_delete_fails_before_rpc(network: MagicMock) -> None:
    client = _match_client(network, [("key", p4info_pb2.MatchField.RANGE, 16)])
    with pytest.raises(CLIUsageError, match=r"low\.\.high"):
        CommandDispatcher(network).dispatch(
            "s1 table del MyIngress.l2_match match: key=100.. priority: 10"
        )
    client._stub.Write.assert_not_called()


@pytest.mark.parametrize(
    "table,match,error",
    [
        ("unknown_table", "key=1&&&255", "NoSuchTableError"),
        ("MyIngress.l2_match", "unknown_field=1&&&255", "NoSuchFieldError"),
    ],
)
def test_typed_match_preserves_schema_errors(
    network: MagicMock, table: str, match: str, error: str
) -> None:
    client = _match_client(network, [("key", p4info_pb2.MatchField.TERNARY, 16)])
    result = CommandDispatcher(network).dispatch(
        f"s1 table add {table} match: {match} action: NoAction priority: 10"
    )
    assert result.startswith(f"error: {error}:")
    client._stub.Write.assert_not_called()


# ---------------------------------------------------------------------------
# table del / clear
# ---------------------------------------------------------------------------


def test_table_del(network: MagicMock) -> None:
    sw = network.switches["s1"]
    sw.client.delete_table_entry = MagicMock(return_value=None)
    d = CommandDispatcher(network)
    out = d.dispatch("s1 table del MyIngress.ipv4_lpm match: hdr.ipv4.dstAddr=10.0.0.0/24")
    assert out == "ok"
    args, _ = sw.client.delete_table_entry.call_args
    assert args[0] == "MyIngress.ipv4_lpm"
    assert args[1] == {"hdr.ipv4.dstAddr": "10.0.0.0/24"}


def test_table_del_with_priority(network: MagicMock) -> None:
    sw = network.switches["s1"]
    sw.client.delete_table_entry = MagicMock(return_value=None)
    d = CommandDispatcher(network)
    d.dispatch("s1 table del t match: a=1 priority: 50")
    _, kwargs = sw.client.delete_table_entry.call_args
    assert kwargs == {"priority": 50}


def test_table_clear(network: MagicMock) -> None:
    sw = network.switches["s1"]
    sw.client.clear_table = MagicMock(return_value=3)
    d = CommandDispatcher(network)
    out = d.dispatch("s1 table clear MyIngress.ipv4_lpm")
    assert out == "cleared 3 entries"


# ---------------------------------------------------------------------------
# Table default actions
# ---------------------------------------------------------------------------


def test_table_default_show_renders_the_action_parameters(network: MagicMock) -> None:
    client = network.switches["s1"].client
    client.get_default_action.return_value = ("MyIngress.set_egress_port", {"port": b"\x02"})

    out = CommandDispatcher(network, color=False).dispatch(
        "s1 table default show MyIngress.ipv4_lpm"
    )

    client.get_default_action.assert_called_once_with("MyIngress.ipv4_lpm")
    assert out == (
        "MyIngress.ipv4_lpm (default action)\n"
        "  action:   MyIngress.set_egress_port\n"
        "  params:   port=2"
    )


@pytest.mark.parametrize(
    ("command", "method", "args"),
    [
        ("set t action: NoAction", "set_default_action", ("t", "NoAction", None)),
        (
            "set t action: MyIngress.set_egress_port params: port=0x2",
            "set_default_action",
            ("t", "MyIngress.set_egress_port", {"port": "0x2"}),
        ),
        ("reset t", "reset_default_action", ("t",)),
    ],
)
def test_table_default_writes_use_the_public_client_api(
    network: MagicMock, command: str, method: str, args: tuple[object, ...]
) -> None:
    d = CommandDispatcher(network)

    assert d.dispatch(f"s1 table default {command}") == "ok"
    getattr(network.switches["s1"].client, method).assert_called_once_with(*args)


@pytest.mark.parametrize(
    ("command", "message"),
    [
        ("", "missing sub-verb"),
        ("unknown t", "unknown sub-verb"),
        ("show", "requires exactly one table name"),
        ("reset t extra", "requires exactly one table name"),
        ("set", "missing table name"),
        ("set t params: port=2", "'action:' section is required"),
        ("set t action: first second", "'action:' must be a single token"),
        ("set t action: NoAction match: x=1", "unknown section marker 'match:'"),
        ("set t action: NoAction priority: 1", "unknown section marker 'priority:'"),
    ],
)
def test_table_default_rejects_bad_syntax_before_calling_client(
    network: MagicMock, command: str, message: str
) -> None:
    with pytest.raises(CLIUsageError, match=message):
        CommandDispatcher(network).dispatch(f"s1 table default {command}")
    assert not network.switches["s1"].client.mock_calls


def test_table_default_displays_write_errors(network: MagicMock) -> None:
    network.switches["s1"].client.reset_default_action.side_effect = P4RuntimeError(
        "table 't' has a constant default action"
    )

    assert CommandDispatcher(network).dispatch("s1 table default reset t") == (
        "error: P4RuntimeError: table 't' has a constant default action"
    )


# ---------------------------------------------------------------------------
# counter
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("packets", "octets"), [(7, 700), (0, 0)])
def test_counter_single_index_renders_one_line(
    network: MagicMock, packets: int, octets: int
) -> None:
    from p4net.control import CounterData

    sw = network.switches["s1"]
    sw.client.read_counter = MagicMock(return_value=CounterData(packets, octets))
    d = CommandDispatcher(network)
    out = d.dispatch("s1 counter MyIngress.ingress_pkts 0")
    assert out == f"pkts={packets} bytes={octets}"
    args, _ = sw.client.read_counter.call_args
    assert args == ("MyIngress.ingress_pkts", 0)


@pytest.mark.parametrize("suffix", ["", " --nonzero"])
def test_counter_no_index_renders_table(network: MagicMock, suffix: str) -> None:
    from p4net.control import CounterData

    sw = network.switches["s1"]
    sw.client.read_counter = MagicMock(return_value={5: CounterData(2, 128), 0: CounterData(1, 64)})
    d = CommandDispatcher(network)
    out = d.dispatch(f"s1 counter MyIngress.ingress_pkts{suffix}")
    assert out.splitlines() == [
        "index  pkts  bytes",
        "    0     1     64",
        "    5     2    128",
    ]
    sw.client.read_counter.assert_called_once_with("MyIngress.ingress_pkts")


def test_counter_nonzero_omits_only_cells_with_both_counts_zero(network: MagicMock) -> None:
    from p4net.control import CounterData

    sw = network.switches["s1"]
    sw.client.read_counter.return_value = {
        20: CounterData(3, 0),
        5: CounterData(0, 100),
        0: CounterData(0, 0),
    }
    d = CommandDispatcher(network)
    command = "s1 counter MyIngress.ingress_pkts"
    assert d.dispatch(f"{command} --nonzero").splitlines() == [
        "index  pkts  bytes",
        "    5     0    100",
        "   20     3      0",
        "(1 zero cell omitted. Use --all for the full table.)",
    ]
    full = d.dispatch(command)
    assert full.splitlines() == [
        "index  pkts  bytes",
        "    0     0      0",
        "    5     0    100",
        "   20     3      0",
    ]
    assert d.dispatch(f"{command} --all") == full
    assert sw.client.read_counter.call_args_list == [call("MyIngress.ingress_pkts")] * 3


def test_counter_all_zero_in_full_and_nonzero_views(network: MagicMock) -> None:
    from p4net.control import CounterData

    network.switches["s1"].client.read_counter.return_value = {
        8: CounterData(0, 0),
        3: CounterData(0, 0),
    }
    d = CommandDispatcher(network)
    command = "s1 counter MyIngress.ingress_pkts"
    assert d.dispatch(command).splitlines() == [
        "index  pkts  bytes",
        "    3     0      0",
        "    8     0      0",
    ]
    assert d.dispatch(f"{command} --nonzero") == (
        "(2 zero cells omitted. Use --all for the full table.)"
    )


def test_counter_table_columns_expand_for_large_values(network: MagicMock) -> None:
    from p4net.control import CounterData

    large_index = 12_345_678
    large_packets = 1_234_567_890_123
    large_bytes = 9_223_372_036_854_775_807
    sw = network.switches["s1"]
    sw.client.read_counter = MagicMock(
        return_value={
            large_index: CounterData(23, 45),
            9: CounterData(large_packets, 45),
            1: CounterData(0, large_bytes),
        }
    )
    d = CommandDispatcher(network, color=True)
    out = d.dispatch("s1 counter MyIngress.ingress_pkts")
    assert out.splitlines() == [
        f"\x1b[1m{'index':>8}  {'pkts':>13}  {'bytes':>19}\x1b[0m",
        f"{1:>8}  {0:>13}  {large_bytes:>19}",
        f"{9:>8}  {large_packets:>13}  {45:>19}",
        f"{large_index:>8}  {23:>13}  {45:>19}",
    ]


@pytest.mark.parametrize("suffix", ["", " --all", " --nonzero"])
def test_counter_no_index_empty(network: MagicMock, suffix: str) -> None:
    sw = network.switches["s1"]
    sw.client.read_counter = MagicMock(return_value={})
    d = CommandDispatcher(network)
    assert d.dispatch(f"s1 counter MyIngress.ingress_pkts{suffix}") == "(no populated cells)"


def test_counter_reset_with_index(network: MagicMock) -> None:
    sw = network.switches["s1"]
    sw.client.reset_counter = MagicMock(return_value=None)
    d = CommandDispatcher(network)
    out = d.dispatch("s1 counter reset MyIngress.ingress_pkts 0")
    assert out == "ok"
    args, _ = sw.client.reset_counter.call_args
    assert args == ("MyIngress.ingress_pkts", 0)


def test_counter_reset_without_index(network: MagicMock) -> None:
    sw = network.switches["s1"]
    sw.client.reset_counter = MagicMock(return_value=None)
    d = CommandDispatcher(network)
    out = d.dispatch("s1 counter reset MyIngress.ingress_pkts")
    assert out == "ok"
    args, _ = sw.client.reset_counter.call_args
    assert args == ("MyIngress.ingress_pkts",)


def test_counter_missing_name(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="missing counter name"):
        d.dispatch("s1 counter")


@pytest.mark.parametrize(
    "command",
    [
        "counter MyIngress.ingress_pkts 0 --all",
        "counter MyIngress.ingress_pkts --all 0",
        "counter MyIngress.ingress_pkts --all --all",
        "counter reset MyIngress.ingress_pkts --all",
        "counter MyIngress.ingress_pkts 0 --nonzero",
        "counter MyIngress.ingress_pkts --nonzero 0",
        "counter MyIngress.ingress_pkts --nonzero --nonzero",
        "counter MyIngress.ingress_pkts --nonzero --all",
        "counter MyIngress.ingress_pkts --all --nonzero",
        "counter reset MyIngress.ingress_pkts --nonzero",
    ],
)
def test_counter_view_options_exclude_other_arguments(network: MagicMock, command: str) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError):
        d.dispatch(f"s1 {command}")
    client = network.switches["s1"].client
    client.read_counter.assert_not_called()
    client.reset_counter.assert_not_called()


def test_counter_help_shows_index_and_view_options(network: MagicMock) -> None:
    assert CommandDispatcher(network).dispatch("help s1 counter") == (
        "s1 counter <name> [<index> | --all | --nonzero]\n"
        "  Read a counter cell or list returned cells."
    )


# ---------------------------------------------------------------------------
# mcast
# ---------------------------------------------------------------------------


def test_mcast_add(network: MagicMock) -> None:
    sw = network.switches["s1"]
    sw.client.add_multicast_group = MagicMock(return_value=None)
    d = CommandDispatcher(network)
    out = d.dispatch("s1 mcast add 5 1,2,3")
    assert out == "ok"
    args, _ = sw.client.add_multicast_group.call_args
    assert args == (5, [1, 2, 3])


def test_mcast_add_invalid_id(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="id must be an integer"):
        d.dispatch("s1 mcast add abc 1,2")


def test_mcast_add_invalid_ports(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="ports must be"):
        d.dispatch("s1 mcast add 1 a,b")


def test_mcast_del(network: MagicMock) -> None:
    sw = network.switches["s1"]
    sw.client.delete_multicast_group = MagicMock(return_value=None)
    d = CommandDispatcher(network)
    out = d.dispatch("s1 mcast del 7")
    assert out == "ok"
    args, _ = sw.client.delete_multicast_group.call_args
    assert args == (7,)


def test_mcast_list(network: MagicMock) -> None:
    sw = network.switches["s1"]
    sw.client.list_multicast_groups = MagicMock(return_value={1: [1, 2, 3], 2: [4]})
    d = CommandDispatcher(network)
    out = d.dispatch("s1 mcast list")
    assert "1: [1, 2, 3]" in out
    assert "2: [4]" in out


def test_mcast_list_empty(network: MagicMock) -> None:
    sw = network.switches["s1"]
    sw.client.list_multicast_groups = MagicMock(return_value={})
    d = CommandDispatcher(network)
    out = d.dispatch("s1 mcast list")
    assert "no multicast groups" in out


def test_mcast_unknown_subverb(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="unknown sub-verb"):
        d.dispatch("s1 mcast nope")


# ---------------------------------------------------------------------------
# Switch top-level dispatch
# ---------------------------------------------------------------------------


def test_switch_unknown_verb(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="unknown verb"):
        d.dispatch("s1 fly")


def test_switch_missing_verb(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="missing verb"):
        d.dispatch("s1")


def test_table_names_for_completion(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    names = d.table_names_for("s1")
    assert "MyIngress.ipv4_lpm" in names


def test_table_names_for_unknown_returns_empty(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    assert d.table_names_for("nope") == []


# ---------------------------------------------------------------------------
# Help registry includes the new switch topics
# ---------------------------------------------------------------------------


def test_help_lists_switch_commands(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    out = d.dispatch("help")
    for topic in (
        "<switch> log",
        "<switch> table list",
        "<switch> table add",
        "<switch> counter",
        "<switch> mcast list",
        "<switch> packet send",
        "<switch> packet listen",
    ):
        assert topic in out


# ---------------------------------------------------------------------------
# packet send / listen
# ---------------------------------------------------------------------------


def test_packet_send_with_metadata(network: MagicMock) -> None:
    sw = network.switches["s1"]
    sw.client.send_packet_out = MagicMock(return_value=None)
    d = CommandDispatcher(network)
    out = d.dispatch("s1 packet send deadbeef metadata: egress_port=1")
    assert out == "ok"
    args, kwargs = sw.client.send_packet_out.call_args
    assert args[0] == b"\xde\xad\xbe\xef"
    assert kwargs["metadata"] == {"egress_port": "1"}


def test_packet_send_without_metadata(network: MagicMock) -> None:
    sw = network.switches["s1"]
    sw.client.send_packet_out = MagicMock(return_value=None)
    d = CommandDispatcher(network)
    out = d.dispatch("s1 packet send deadbeef")
    assert out == "ok"
    args, kwargs = sw.client.send_packet_out.call_args
    assert args[0] == b"\xde\xad\xbe\xef"
    assert kwargs["metadata"] == {}


def test_packet_send_invalid_hex_raises(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="invalid hex payload"):
        d.dispatch("s1 packet send xyz123")


def test_packet_send_odd_length_hex_raises(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="invalid hex payload"):
        d.dispatch("s1 packet send abc")


def test_packet_send_missing_payload_raises(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="missing hex payload"):
        d.dispatch("s1 packet send")


def test_packet_send_renders_client_error(network: MagicMock) -> None:
    sw = network.switches["s1"]
    sw.client.send_packet_out = MagicMock(side_effect=RuntimeError("nope"))
    d = CommandDispatcher(network)
    out = d.dispatch("s1 packet send deadbeef")
    assert out.startswith("error: RuntimeError:")


def test_packet_listen_returns_packets(network: MagicMock) -> None:
    sw = network.switches["s1"]
    deregister = MagicMock()
    captured_handler: list = []

    def fake_on_packet_in(handler):
        captured_handler.append(handler)
        # Synchronously deliver a single packet so listen returns immediately.
        handler(b"\xde\xad\xbe\xef", {"ingress_port": 1})
        return deregister

    sw.client.on_packet_in = MagicMock(side_effect=fake_on_packet_in)
    d = CommandDispatcher(network)
    out = d.dispatch("s1 packet listen count=1 timeout=0.1")
    assert "[ingress_port=1]" in out
    assert "deadbeef" in out
    deregister.assert_called_once()


def test_packet_listen_no_packets_within_timeout(network: MagicMock) -> None:
    sw = network.switches["s1"]
    deregister = MagicMock()
    sw.client.on_packet_in = MagicMock(return_value=deregister)
    d = CommandDispatcher(network)
    out = d.dispatch("s1 packet listen count=1 timeout=0.05")
    assert out == "(no packets within 0.05s)"
    deregister.assert_called_once()


def test_packet_listen_truncates_long_hex(network: MagicMock) -> None:
    sw = network.switches["s1"]
    long_payload = bytes(range(64))  # 128 hex chars

    def fake_on_packet_in(handler):
        handler(long_payload, {"ingress_port": 7})
        return MagicMock()

    sw.client.on_packet_in = MagicMock(side_effect=fake_on_packet_in)
    d = CommandDispatcher(network)
    out = d.dispatch("s1 packet listen count=1 timeout=0.1")
    assert "..." in out
    assert "[ingress_port=7]" in out


def test_packet_listen_unknown_option_raises(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="unknown option"):
        d.dispatch("s1 packet listen frobnicate=42")


def test_packet_listen_zero_count_raises(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="positive"):
        d.dispatch("s1 packet listen count=0")


def test_packet_unknown_subverb(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="unknown sub-verb"):
        d.dispatch("s1 packet bogus")


def test_packet_missing_subverb(network: MagicMock) -> None:
    d = CommandDispatcher(network)
    with pytest.raises(CLIUsageError, match="missing sub-verb"):
        d.dispatch("s1 packet")


_KEEP_ALIVE: type = Any  # keep `Any` import live; used implicitly above


@pytest.mark.parametrize("deliver_immediately", [False, True])
@pytest.mark.parametrize(
    "value",
    [
        "-1",
        "-0.01",
        "nan",
        "NaN",
        "inf",
        "-inf",
        "1e309",
        "1e308",
        str(threading.TIMEOUT_MAX + 1),
    ],
)
def test_packet_listen_invalid_timeout_never_registers(
    network: MagicMock, value: str, deliver_immediately: bool
) -> None:
    client = network.switches["s1"].client
    deregister = MagicMock()

    def register(handler):
        if deliver_immediately:
            handler(b"packet", {})
        return deregister

    client.on_packet_in.side_effect = register
    progress = MagicMock()
    dispatcher = CommandDispatcher(network, on_progress=progress)
    with pytest.raises(CLIUsageError, match="timeout") as error:
        dispatcher.dispatch(f"s1 packet listen timeout={value}")
    assert str(error.value).startswith("s1 packet listen:")
    client.on_packet_in.assert_not_called()
    progress.assert_not_called()
    deregister.assert_not_called()


@pytest.mark.parametrize("value", [None, "0", "0.05", "1e-3", str(threading.TIMEOUT_MAX)])
def test_packet_listen_valid_timeout_captures_and_deregisters(
    network: MagicMock, value: str | None
) -> None:
    client = network.switches["s1"].client
    deregister = MagicMock()

    def register(handler):
        handler(b"\xde\xad\xbe\xef", {"ingress_port": 1})
        return deregister

    client.on_packet_in.side_effect = register
    command = "s1 packet listen count=1" + (f" timeout={value}" if value is not None else "")
    assert CommandDispatcher(network).dispatch(command) == "[ingress_port=1] deadbeef"
    client.on_packet_in.assert_called_once()
    deregister.assert_called_once()


def test_packet_listen_zero_timeout_without_packets_deregisters(network: MagicMock) -> None:
    deregister = MagicMock()
    network.switches["s1"].client.on_packet_in.return_value = deregister
    progress = MagicMock()
    dispatcher = CommandDispatcher(network, on_progress=progress)
    assert dispatcher.dispatch("s1 packet listen timeout=0") == "0/1 packets received (timeout)"
    progress.assert_not_called()
    deregister.assert_called_once()


@pytest.mark.parametrize("interrupt_during_progress", [False, True])
def test_packet_listen_interruption_deregisters(
    network: MagicMock, interrupt_during_progress: bool
) -> None:
    deregister = MagicMock()
    network.switches["s1"].client.on_packet_in.return_value = deregister
    header = "Waiting for 1 packet on s1 (up to 1s)..."

    def show(message: str) -> None:
        if interrupt_during_progress and message == header:
            raise KeyboardInterrupt
        if message != header:
            deregister.assert_called_once()

    progress = MagicMock(side_effect=show)
    with (
        patch("threading.Condition.wait_for", side_effect=KeyboardInterrupt) as wait,
        pytest.raises(KeyboardInterrupt),
    ):
        CommandDispatcher(network, on_progress=progress).dispatch("s1 packet listen timeout=1")
    assert progress.call_args_list == [call(header), call("0/1 packets received")]
    if interrupt_during_progress:
        wait.assert_not_called()
    else:
        wait.assert_called_once()
        assert wait.call_args.kwargs["timeout"] == pytest.approx(1.0, abs=0.01)
    deregister.assert_called_once()


def test_packet_listen_without_options_uses_default_timeout(network: MagicMock) -> None:
    deregister = MagicMock()
    client = network.switches["s1"].client
    client.on_packet_in.return_value = deregister
    with patch("threading.Condition.wait_for", return_value=False) as wait:
        output = CommandDispatcher(network).dispatch("s1 packet listen")
    assert output == "(no packets within 10.0s)"
    assert wait.call_args.kwargs["timeout"] == pytest.approx(10.0, abs=0.01)
    client.on_packet_in.assert_called_once()
    deregister.assert_called_once()


def test_packet_listen_timeout_includes_time_spent_showing_packets(network: MagicMock) -> None:
    client = network.switches["s1"].client
    deregister = MagicMock()
    client.on_packet_in.return_value = deregister
    start = 1.0
    first_packet = "[ingress_port=1] deadbeef"

    def show(message: str) -> None:
        handler = client.on_packet_in.call_args.args[0]
        if message.startswith("Waiting"):
            handler(bytes.fromhex("deadbeef"), {"ingress_port": 1})
        elif message == first_packet:
            clock.return_value = start + 4.0
            handler(bytes.fromhex("aabbcc"), {"ingress_port": 1})

    progress = MagicMock(side_effect=show)
    with patch("p4net.cli.dispatcher.monotonic", return_value=start) as clock:
        result = CommandDispatcher(network, on_progress=progress).dispatch(
            "s1 packet listen count=2 timeout=3"
        )
    assert result == "1/2 packets received (timeout)"
    assert progress.call_args_list == [
        call("Waiting for 2 packets on s1 (up to 3s)..."),
        call(first_packet),
    ]
    deregister.assert_called_once()


def test_packet_listen_without_options_captures_only_one_packet(network: MagicMock) -> None:
    deregister = MagicMock()
    client = network.switches["s1"].client

    def register(handler):
        handler(b"first", {"ingress_port": 1})
        handler(b"second", {"ingress_port": 2})
        return deregister

    client.on_packet_in.side_effect = register
    assert CommandDispatcher(network).dispatch("s1 packet listen") == "[ingress_port=1] 6669727374"
    deregister.assert_called_once()


@pytest.mark.parametrize("options", ['""', ",", "garbage", "timeout=", "count=", "unknown=1"])
def test_packet_listen_malformed_options_still_fail(network: MagicMock, options: str) -> None:
    with pytest.raises(CLIUsageError):
        CommandDispatcher(network).dispatch(f"s1 packet listen {options}")
    network.switches["s1"].client.on_packet_in.assert_not_called()
