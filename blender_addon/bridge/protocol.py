"""Cloth Studio AI Pro IPC protocol v1 (Python side).

Mirrors docs/02_通信协议草案_v0.1.md and engine/core/src/protocol.cpp.
Frame layout: 32-byte little-endian header + UTF-8 JSON envelope + optional binary body.
"""
from __future__ import annotations

import json
import struct
import zlib
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

MAGIC = b"CSP1"
HEADER_SIZE = 32
MAX_PAYLOAD_BYTES = 256 * 1024 * 1024
PROTOCOL_MAJOR = 1
PROTOCOL_MINOR = 0
PROTOCOL_VERSION = f"{PROTOCOL_MAJOR}.{PROTOCOL_MINOR}"

FLAG_RESPONSE = 1 << 0
FLAG_ERROR = 1 << 1
FLAG_BINARY_COMPRESSED = 1 << 2

# struct: magic, major, minor, msg_type, flags, request_id, json_len, binary_len, sequence, crc32
HEADER_STRUCT = struct.Struct("<4sHHHHIIIII")

MSG_HELLO = 1
MSG_CAPABILITIES = 2
MSG_CREATE_SCENE = 10
MSG_SCENE_CREATED = 11
MSG_SET_SIMULATION = 12
MSG_CONFIG_APPLIED = 13
MSG_UPDATE_COLLIDERS = 14
MSG_COLLIDERS_UPDATED = 15
MSG_UPDATE_COLLIDER_TRANSFORMS = 16
MSG_COLLIDER_TRANSFORMS_UPDATED = 17
MSG_UPDATE_COLLIDER_DEFORM = 18
MSG_COLLIDER_DEFORM_UPDATED = 19
MSG_START = 20
MSG_CONTROL = 21
MSG_COMMAND_ACK = 22
MSG_STATE = 23
MSG_PROGRESS = 24
MSG_UPDATE_PIN_TARGETS = 25
MSG_PIN_TARGETS_UPDATED = 26
MSG_FRAME_RESULT = 30
MSG_BAKE = 40
MSG_BAKE_DONE = 41
MSG_BAKE_CANCEL = 42
MSG_INVERSE_FIT = 60
MSG_WARNING = 50
MSG_ERROR = 51
MSG_SHUTDOWN = 99

MSG_TYPE_CODES = {
    "HELLO": MSG_HELLO,
    "CAPABILITIES": MSG_CAPABILITIES,
    "CREATE_SCENE": MSG_CREATE_SCENE,
    "SCENE_CREATED": MSG_SCENE_CREATED,
    "SET_SIMULATION": MSG_SET_SIMULATION,
    "CONFIG_APPLIED": MSG_CONFIG_APPLIED,
    "UPDATE_COLLIDERS": MSG_UPDATE_COLLIDERS,
    "COLLIDERS_UPDATED": MSG_COLLIDERS_UPDATED,
    "UPDATE_COLLIDER_TRANSFORMS": MSG_UPDATE_COLLIDER_TRANSFORMS,
    "COLLIDER_TRANSFORMS_UPDATED": MSG_COLLIDER_TRANSFORMS_UPDATED,
    "UPDATE_COLLIDER_DEFORM": MSG_UPDATE_COLLIDER_DEFORM,
    "COLLIDER_DEFORM_UPDATED": MSG_COLLIDER_DEFORM_UPDATED,
    "START": MSG_START,
    "PAUSE": MSG_CONTROL,
    "RESUME": MSG_CONTROL,
    "STEP": MSG_CONTROL,
    "STOP": MSG_CONTROL,
    "RESET": MSG_CONTROL,
    "GRAB": MSG_CONTROL,
    "COMMAND_ACK": MSG_COMMAND_ACK,
    "STATE": MSG_STATE,
    "PROGRESS": MSG_PROGRESS,
    "UPDATE_PIN_TARGETS": MSG_UPDATE_PIN_TARGETS,
    "PIN_TARGETS_UPDATED": MSG_PIN_TARGETS_UPDATED,
    "FRAME_RESULT": MSG_FRAME_RESULT,
    "BAKE": MSG_BAKE,
    "BAKE_DONE": MSG_BAKE_DONE,
    "BAKE_CANCEL": MSG_BAKE_CANCEL,
    "INVERSE_FIT": MSG_INVERSE_FIT,
    "WARNING": MSG_WARNING,
    "ERROR": MSG_ERROR,
    "SHUTDOWN": MSG_SHUTDOWN,
}


class ProtocolError(Exception):
    pass


@dataclass
class Header:
    protocol_major: int = PROTOCOL_MAJOR
    protocol_minor: int = PROTOCOL_MINOR
    msg_type: int = 0
    flags: int = 0
    request_id: int = 0
    json_len: int = 0
    binary_len: int = 0
    sequence: int = 0
    crc32: int = 0


@dataclass
class Frame:
    header: Header
    envelope: Dict[str, Any]
    binary: bytes = b""

    @property
    def type(self) -> str:
        return str(self.envelope.get("type", ""))

    @property
    def payload(self) -> Dict[str, Any]:
        p = self.envelope.get("payload")
        return p if isinstance(p, dict) else {}


def crc32(data: bytes, seed: int = 0) -> int:
    return (zlib.crc32(data, seed) & 0xFFFFFFFF)


def encode_frame(
    type_name: str,
    payload: Optional[Dict[str, Any]] = None,
    *,
    request_id: int = 0,
    job_id: str = "",
    binary: bytes = b"",
    flags: int = 0,
    sequence: int = 0,
    protocol_major: int = PROTOCOL_MAJOR,
    protocol_minor: int = PROTOCOL_MINOR,
) -> bytes:
    if type_name not in MSG_TYPE_CODES:
        raise ProtocolError(f"unknown message type: {type_name}")
    if len(binary) > MAX_PAYLOAD_BYTES:
        raise ProtocolError("binary payload exceeds 256 MiB limit")
    envelope = {
        "type": type_name,
        "protocol_version": f"{protocol_major}.{protocol_minor}",
        "request_id": int(request_id),
        "job_id": job_id or "",
        "payload": payload if payload is not None else {},
    }
    json_bytes = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    body = json_bytes + bytes(binary)
    if len(body) > MAX_PAYLOAD_BYTES:
        raise ProtocolError("frame payload exceeds 256 MiB limit")
    checksum = crc32(body)
    header = HEADER_STRUCT.pack(
        MAGIC,
        protocol_major,
        protocol_minor,
        MSG_TYPE_CODES[type_name],
        flags,
        request_id,
        len(json_bytes),
        len(binary),
        sequence & 0xFFFFFFFF,
        checksum,
    )
    return header + body


def parse_header(raw: bytes) -> Header:
    if len(raw) < HEADER_SIZE:
        raise ProtocolError("short header")
    (magic, major, minor, msg_type, flags, req_id, json_len, binary_len, sequence, checksum) = (
        HEADER_STRUCT.unpack(raw[:HEADER_SIZE])
    )
    if magic != MAGIC:
        raise ProtocolError(f"bad magic: {magic!r}")
    if json_len + binary_len > MAX_PAYLOAD_BYTES:
        raise ProtocolError("frame payload exceeds 256 MiB limit")
    return Header(major, minor, msg_type, flags, req_id, json_len, binary_len, sequence, checksum)


def decode_frame(header: Header, body: bytes) -> Frame:
    if len(body) != header.json_len + header.binary_len:
        raise ProtocolError("body length mismatch")
    if header.crc32 != 0:
        actual = crc32(body)
        if actual != header.crc32:
            raise ProtocolError(f"crc32 mismatch: expected 0x{header.crc32:08x}, got 0x{actual:08x}")
    json_bytes = body[: header.json_len]
    binary = body[header.json_len :]
    try:
        envelope = json.loads(json_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"invalid JSON envelope: {exc}") from exc
    if not isinstance(envelope, dict) or not isinstance(envelope.get("type"), str):
        raise ProtocolError("envelope missing type")
    return Frame(header=header, envelope=envelope, binary=binary)


class FrameStream:
    """Incremental decoder that tolerates partial reads from a byte stream."""

    def __init__(self, max_buffer: int = MAX_PAYLOAD_BYTES + HEADER_SIZE + 1024):
        self._buf = bytearray()
        self._max_buffer = max_buffer

    def feed(self, data: bytes) -> None:
        self._buf.extend(data)
        if len(self._buf) > self._max_buffer:
            raise ProtocolError("receive buffer exceeds limit")

    def pop_frame(self) -> Optional[Frame]:
        if len(self._buf) < HEADER_SIZE:
            return None
        header = parse_header(bytes(self._buf[:HEADER_SIZE]))
        total = HEADER_SIZE + header.json_len + header.binary_len
        if total > self._max_buffer:
            raise ProtocolError("incoming frame exceeds limit")
        if len(self._buf) < total:
            return None
        body = bytes(self._buf[HEADER_SIZE:total])
        del self._buf[:total]
        return decode_frame(header, body)

    def pending_bytes(self) -> int:
        return len(self._buf)
