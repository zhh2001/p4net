"""Build P4Runtime RegisterEntry requests and assemble streamed bit<W> cells."""

from __future__ import annotations

from typing import Any

from p4.v1 import p4runtime_pb2

from p4net.control.codec import canonicalize, decode_int, encode_int
from p4net.control.exceptions import EncodingError, P4RuntimeError
from p4net.control.p4info_index import RegisterSpec


def _check_index(spec: RegisterSpec, index: int) -> None:
    if isinstance(index, bool) or not isinstance(index, int):
        raise EncodingError(f"register {spec.name!r} index must be an integer")
    if not 0 <= index < spec.size:
        raise EncodingError(f"register {spec.name!r} index {index} out of range [0, {spec.size})")


def _check_register(spec: RegisterSpec) -> None:
    if spec.bitwidth <= 0:
        raise EncodingError(f"register {spec.name!r} must have bit<W> cells")


def register_write_request(
    spec: RegisterSpec,
    index: int,
    value: int,
    *,
    device_id: int,
    election_id: tuple[int, int],
    role: str | None = None,
) -> Any:
    """Build a single-cell MODIFY. Omitting the index would write the whole array."""
    _check_register(spec)
    _check_index(spec, index)
    request = p4runtime_pb2.WriteRequest(device_id=device_id)
    if role:
        request.role = role
    request.election_id.high, request.election_id.low = election_id
    entry = request.updates.add(type=p4runtime_pb2.Update.MODIFY).entity.register_entry
    entry.register_id = spec.id
    entry.index.index = index
    entry.data.bitstring = canonicalize(encode_int(value, spec.bitwidth))
    return request


class RegisterRead:
    """Keep one read request and its cells together across ReadResponse messages."""

    def __init__(
        self, spec: RegisterSpec, index: int | None, *, device_id: int, role: str | None = None
    ) -> None:
        _check_register(spec)
        self._spec = spec
        self._index = index
        self._cells: dict[int, int] = {}
        self.request = p4runtime_pb2.ReadRequest(device_id=device_id)
        if role:
            self.request.role = role
        entry = self.request.entities.add().register_entry
        entry.register_id = spec.id
        if index is not None:
            _check_index(spec, index)
            entry.index.index = index

    def add(self, response: Any) -> None:
        spec = self._spec
        for entity in response.entities:
            entry = entity.register_entry
            if not entity.HasField("register_entry") or entry.register_id != spec.id:
                raise P4RuntimeError(f"unexpected entity while reading register {spec.name!r}")
            if not entry.HasField("index"):
                raise P4RuntimeError(f"missing index for register {spec.name!r}")
            index = int(entry.index.index)
            if not 0 <= index < spec.size or (self._index is not None and index != self._index):
                raise P4RuntimeError(f"unexpected index {index} for register {spec.name!r}")
            if index in self._cells:
                raise P4RuntimeError(f"duplicate index {index} for register {spec.name!r}")
            if not entry.data.bitstring:
                raise P4RuntimeError(f"missing bitstring for register {spec.name}[{index}]")
            self._cells[index] = decode_int(entry.data.bitstring, spec.bitwidth)

    def result(self) -> int | list[int]:
        spec = self._spec
        if self._index is not None:
            if self._index not in self._cells:
                raise P4RuntimeError(f"missing register cell {spec.name}[{self._index}]")
            return self._cells[self._index]
        if len(self._cells) != spec.size:
            raise P4RuntimeError(
                f"register {spec.name!r} expected {spec.size} cells, got {len(self._cells)}"
            )
        return [self._cells[i] for i in range(spec.size)]
