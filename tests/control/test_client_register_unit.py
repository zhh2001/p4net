"""Synchronous RegisterEntry requests, stream decoding and client lifecycle."""

from __future__ import annotations

import queue
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import grpc
import pytest
from google.rpc import code_pb2, status_pb2
from p4.config.v1 import p4info_pb2
from p4.v1 import p4runtime_pb2
from pytest_mock import MockerFixture

import p4net.control  # noqa: F401  (sets protobuf python-impl env var)
from p4net.control import (
    ConnectionError,
    EncodingError,
    NoSuchRegisterError,
    NotPrimaryError,
    P4RuntimeClient,
    P4RuntimeError,
)

NAME = "MyIngress.test_register"
REGISTER_ID = 0x16000001


class FakeStreamCall:
    def __init__(self) -> None:
        self.responses: queue.Queue[Any] = queue.Queue()
        self.requests_seen: list[Any] = []
        self._cancelled = False
        self._reader: threading.Thread | None = None
        self._request_iter: Iterator[Any] | None = None

    def attach_request_iter(self, request_iter: Iterator[Any]) -> None:
        self._request_iter = request_iter
        self._reader = threading.Thread(target=self._drain, daemon=True)
        self._reader.start()

    def _drain(self) -> None:
        assert self._request_iter is not None
        try:
            for req in self._request_iter:
                self.requests_seen.append(req)
                if self._cancelled:
                    break
        except Exception:
            pass

    def __iter__(self) -> Iterator[Any]:
        return self

    def __next__(self) -> Any:
        item = self.responses.get()
        if item is StopIteration:
            raise StopIteration
        return item

    def cancel(self) -> None:
        self._cancelled = True
        self.responses.put(StopIteration)


def _make_arbitration_response(device_id: int, election_id: tuple[int, int]) -> Any:
    resp = p4runtime_pb2.StreamMessageResponse()
    resp.arbitration.device_id = device_id
    resp.arbitration.election_id.high = election_id[0]
    resp.arbitration.election_id.low = election_id[1]
    resp.arbitration.status.code = 0
    return resp


def _build_p4info_with_register(
    *,
    bitwidth: int = 32,
    size: int = 16,
) -> p4info_pb2.P4Info:
    p = p4info_pb2.P4Info()
    r = p.registers.add()
    r.preamble.id = REGISTER_ID
    r.preamble.name = NAME
    r.type_spec.bitstring.bit.bitwidth = bitwidth
    r.size = size
    return p


def _stub() -> MagicMock:
    stream = FakeStreamCall()
    stream.responses.put(_make_arbitration_response(7, (12, 34)))
    stub = MagicMock()

    def stream_channel(request_iter: Iterator[Any]) -> FakeStreamCall:
        stream.attach_request_iter(request_iter)
        return stream

    stub.StreamChannel.side_effect = stream_channel
    return stub


@pytest.fixture
def client(tmp_path: Path, mocker: MockerFixture) -> Iterator[P4RuntimeClient]:
    mocker.patch("p4net.control.client.grpc.insecure_channel", return_value=MagicMock())
    mocker.patch(
        "p4net.control.client.p4runtime_pb2_grpc.P4RuntimeStub", side_effect=lambda _: _stub()
    )
    (tmp_path / "pipeline.json").write_bytes(b"{}")
    with P4RuntimeClient("localhost:50051", 7, election_id=(12, 34), role="lab") as client:
        _push(client, tmp_path)
        yield client


def _push(client: P4RuntimeClient, tmp_path: Path, *, bitwidth: int = 32) -> None:
    info = tmp_path / "pipeline.p4info.txtpb"
    info.write_text(str(_build_p4info_with_register(bitwidth=bitwidth)))
    client.set_pipeline_config(bmv2_json=tmp_path / "pipeline.json", p4info=info)


def _response(*cells: tuple[int, bytes]) -> Any:
    response = p4runtime_pb2.ReadResponse()
    for i, data in cells:
        entry = response.entities.add().register_entry
        entry.register_id = REGISTER_ID
        entry.index.index = i
        entry.data.bitstring = data
    return response


@pytest.mark.parametrize(
    ("index", "value", "encoded"),
    [(0, 0, b"\x00"), (3, 0xCAFE, b"\xca\xfe"), (15, 2**32 - 1, b"\xff" * 4)],
)
def test_write_register_modify(
    client: P4RuntimeClient, index: int, value: int, encoded: bytes
) -> None:
    client.write_register(NAME, index, value, timeout=1.25)
    request = client._stub.Write.call_args.args[0]
    client._stub.Write.assert_called_once_with(request, timeout=1.25)
    assert (request.device_id, request.role) == (7, "lab")
    assert (request.election_id.high, request.election_id.low) == (12, 34)
    (update,) = request.updates
    assert update.type == p4runtime_pb2.Update.MODIFY
    entry = update.entity.register_entry
    assert entry.register_id == REGISTER_ID
    assert entry.HasField("index") and entry.index.index == index
    assert entry.data.bitstring == encoded


@pytest.mark.parametrize("index", [0, 5, 15])
def test_read_register_cell(client: P4RuntimeClient, index: int) -> None:
    client._stub.Read.return_value = [_response((index, b"\xbe\xef"))]
    assert client.read_register(NAME, index, timeout=2.5) == 0xBEEF
    request = client._stub.Read.call_args.args[0]
    client._stub.Read.assert_called_once_with(request, timeout=2.5)
    assert (request.device_id, request.role) == (7, "lab")
    (entity,) = request.entities
    entry = entity.register_entry
    assert entry.register_id == REGISTER_ID
    assert entry.HasField("index") and entry.index.index == index
    assert not entry.HasField("data")


def test_read_array_orders_cells_across_responses(client: P4RuntimeClient) -> None:
    cells = [(i, bytes([i])) for i in reversed(range(16))]
    client._stub.Read.return_value = iter([_response(*cells[:6]), _response(*cells[6:])])
    assert client.read_register(NAME) == list(range(16))
    request = client._stub.Read.call_args.args[0]
    client._stub.Read.assert_called_once_with(request, timeout=5.0)
    (entity,) = request.entities
    assert entity.register_entry.register_id == REGISTER_ID
    assert not entity.register_entry.HasField("index")


@pytest.mark.parametrize("index", [-1, 16, True, 2.5, "0"])
def test_invalid_index_rejected_locally(client: P4RuntimeClient, index: Any) -> None:
    with pytest.raises(EncodingError, match="index"):
        client.write_register(NAME, index, 1)
    with pytest.raises(EncodingError, match="index"):
        client.read_register(NAME, index)
    client._stub.Read.assert_not_called()
    client._stub.Write.assert_not_called()


def test_write_never_omits_index(client: P4RuntimeClient) -> None:
    with pytest.raises(EncodingError, match="index"):
        client.write_register(NAME, None, 5)  # type: ignore[arg-type]
    client._stub.Write.assert_not_called()


@pytest.mark.parametrize("value", [-1, 2**32, True, 2.5, "2"])
def test_invalid_value_rejected_locally(client: P4RuntimeClient, value: Any) -> None:
    with pytest.raises(EncodingError):
        client.write_register(NAME, 0, value)
    client._stub.Write.assert_not_called()


def test_non_byte_aligned_register(client: P4RuntimeClient, tmp_path: Path) -> None:
    _push(client, tmp_path, bitwidth=9)
    client.write_register(NAME, 0, 511)
    entry = client._stub.Write.call_args.args[0].updates[0].entity.register_entry
    assert entry.data.bitstring == b"\x01\xff"
    client._stub.Read.return_value = [_response((0, b"\x02\x00"))]
    with pytest.raises(EncodingError, match="does not fit"):
        client.read_register(NAME, 0)


def test_unsupported_register_type(client: P4RuntimeClient, tmp_path: Path) -> None:
    info = _build_p4info_with_register()
    info.registers[0].type_spec.bitstring.int.bitwidth = 16
    path = tmp_path / "signed.p4info.txtpb"
    path.write_text(str(info))
    client.set_pipeline_config(bmv2_json=tmp_path / "pipeline.json", p4info=path)
    with pytest.raises(EncodingError, match="bit<W>"):
        client.read_register(NAME)
    with pytest.raises(EncodingError, match="bit<W>"):
        client.write_register(NAME, 0, 7)
    client._stub.Read.assert_not_called()
    client._stub.Write.assert_not_called()


def test_no_such_register(client: P4RuntimeClient) -> None:
    with pytest.raises(NoSuchRegisterError, match="no register named 'missing'"):
        client.write_register("missing", 0, 1)
    with pytest.raises(NoSuchRegisterError, match="no register named 'missing'"):
        client.read_register("missing")
    client._stub.Read.assert_not_called()
    client._stub.Write.assert_not_called()


@pytest.mark.parametrize(
    ("issue", "message"),
    [
        ("absent", "missing register cell"),
        ("wrong kind", "unexpected entity"),
        ("wrong id", "unexpected entity"),
        ("no index", "missing index"),
        ("wrong cell", "unexpected index"),
        ("no data", "missing bitstring"),
        ("wrong type", "missing bitstring"),
        ("empty", "missing bitstring"),
        ("overflow", "too wide"),
    ],
)
def test_invalid_cell_response(client: P4RuntimeClient, issue: str, message: str) -> None:
    response = _response((0, b"\x01"))
    entity = response.entities[0]
    entry = entity.register_entry
    if issue == "wrong kind":
        entity.counter_entry.counter_id = 123
    elif issue == "wrong id":
        entry.register_id += 1
    elif issue == "no index":
        entry.ClearField("index")
    elif issue == "wrong cell":
        entry.index.index = 1
    elif issue == "no data":
        entry.ClearField("data")
    elif issue == "wrong type":
        entry.data.bool = True
    elif issue == "empty":
        entry.data.bitstring = b""
    elif issue == "overflow":
        entry.data.bitstring = b"\xff" * 5
    client._stub.Read.return_value = [] if issue == "absent" else [response]
    with pytest.raises(P4RuntimeError, match=message):
        client.read_register(NAME, 0)


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ([], "expected 16 cells, got 1"),
        ([(0, b"\x02")], "duplicate index"),
        ([(16, b"\x02")], "unexpected index"),
        ([(-1, b"\x02")], "unexpected index"),
    ],
)
def test_invalid_array_response(
    client: P4RuntimeClient, extra: list[tuple[int, bytes]], message: str
) -> None:
    client._stub.Read.return_value = [_response((0, b"\x01")), _response(*extra)]
    with pytest.raises(P4RuntimeError, match=message):
        client.read_register(NAME)


@pytest.mark.parametrize(
    ("status_code", "error_type"),
    [
        (code_pb2.PERMISSION_DENIED, NotPrimaryError),
        (code_pb2.UNIMPLEMENTED, P4RuntimeError),
        (code_pb2.DEADLINE_EXCEEDED, P4RuntimeError),
    ],
)
@pytest.mark.parametrize("wrapped", [True, False])
def test_write_error_no_retry(
    client: P4RuntimeClient, status_code: int, error_type: type[P4RuntimeError], wrapped: bool
) -> None:
    error = grpc.RpcError()
    code = grpc.StatusCode[code_pb2.Code.Name(status_code)]
    error.code = lambda: grpc.StatusCode.UNKNOWN if wrapped else code
    error.details = lambda: ""
    if wrapped:
        status = status_pb2.Status(code=code_pb2.UNKNOWN)
        status.details.add().Pack(p4runtime_pb2.Error(canonical_code=status_code))
        error.trailing_metadata = lambda: (("grpc-status-details-bin", status.SerializeToString()),)
    client._stub.Write.side_effect = error
    with pytest.raises(error_type) as raised:
        client.write_register(NAME, 0, 7)
    assert raised.value.__cause__ is error
    if error_type is P4RuntimeError:
        assert code.name in str(raised.value)
    assert client.is_connected()
    client._stub.Write.assert_called_once()


def test_read_error_after_partial_response(client: P4RuntimeClient) -> None:
    error = grpc.RpcError()
    error.code = lambda: grpc.StatusCode.UNIMPLEMENTED
    error.details = lambda: "Register reads are not supported yet"

    def read() -> Iterator[Any]:
        yield _response((0, b"\x00"))
        raise error

    client._stub.Read.return_value = read()
    with pytest.raises(P4RuntimeError, match="UNIMPLEMENTED") as raised:
        client.read_register(NAME)
    assert raised.value.__cause__ is error
    client._stub.Read.assert_called_once()


@pytest.mark.parametrize("change", ["reconnect", "p4info"])
@pytest.mark.parametrize(
    ("method", "args", "expected"),
    [
        ("write_register", (5, 17), None),
        ("read_register", (5,), 53),
        ("read_register", (), [53] * 16),
    ],
)
def test_register_operations_keep_their_connection_and_p4info(
    client: P4RuntimeClient,
    tmp_path: Path,
    mocker: MockerFixture,
    change: str,
    method: str,
    args: tuple[int, ...],
    expected: int | list[int] | None,
) -> None:
    old_stub = client._stub
    original_index = client.index
    lookup = original_index.register_by_name
    preparing, release = threading.Event(), threading.Event()

    def hold_lookup(register: str) -> Any:
        preparing.set()
        assert release.wait(timeout=3.0)
        return lookup(register)

    mocker.patch.object(original_index, "register_by_name", side_effect=hold_lookup)
    with ThreadPoolExecutor(max_workers=1) as worker:
        operation = getattr(client, method)
        pending = worker.submit(operation, NAME, *args)
        try:
            assert preparing.wait(timeout=1.0)
            if change == "reconnect":
                client.disconnect()
                client.connect(timeout=1.0)
            _push(client, tmp_path, bitwidth=24)
        finally:
            release.set()

        error = ConnectionError if change == "reconnect" else P4RuntimeError
        message = "closed during a register" if change == "reconnect" else "P4Info changed"
        with pytest.raises(error, match=message):
            pending.result(timeout=1.0)
        for stub in (old_stub, client._stub):
            stub.Read.assert_not_called()
            stub.Write.assert_not_called()

    client._stub.Read.return_value = [
        _response(*[(i, b"\x35") for i in (range(16) if not args else [5])])
    ]
    assert operation(NAME, *args) == expected


@pytest.mark.parametrize("write", [False, True])
def test_pipeline_waits_for_register_rpc(
    client: P4RuntimeClient, tmp_path: Path, write: bool
) -> None:
    running, release = threading.Event(), threading.Event()
    changing, changed = threading.Event(), threading.Event()

    def hold_rpc(*args: Any, **kwargs: Any) -> Any:
        running.set()
        assert release.wait(timeout=3.0)
        return [_response((5, b"\x35"))]

    def change_pipeline() -> None:
        changing.set()
        _push(client, tmp_path, bitwidth=24)
        changed.set()

    with ThreadPoolExecutor(max_workers=2) as workers:
        if write:
            client._stub.Write.side_effect = hold_rpc
            pending = workers.submit(client.write_register, NAME, 5, 12)
        else:
            client._stub.Read.side_effect = hold_rpc
            pending = workers.submit(client.read_register, NAME, 5)
        try:
            assert running.wait(timeout=1.0)
            transition = workers.submit(change_pipeline)
            assert changing.wait(timeout=1.0)
            assert not changed.wait(timeout=0.1)
        finally:
            release.set()
        assert pending.result(timeout=1.0) == (None if write else 53)
        transition.result(timeout=1.0)
        assert client.index.register_by_name(NAME).bitwidth == 24


def test_disconnect_discards_completed_read(client: P4RuntimeClient) -> None:
    def read() -> Iterator[Any]:
        yield _response((5, b"\x35"))
        client.disconnect()

    client._stub.Read.return_value = read()
    with pytest.raises(ConnectionError, match="closed during a register read"):
        client.read_register(NAME, 5)
