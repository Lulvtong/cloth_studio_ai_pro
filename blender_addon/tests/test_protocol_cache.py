"""Unit tests for protocol framing and .cspc cache reader (no engine needed)."""
from __future__ import annotations

import os
import struct
import sys
import tempfile
import zlib
from pathlib import Path

ADDON_DIR = Path(__file__).resolve().parents[1]
if str(ADDON_DIR) not in sys.path:
    sys.path.insert(0, str(ADDON_DIR))

from bridge.protocol import (  # noqa: E402
    FLAG_ERROR,
    HEADER_STRUCT,
    MAGIC,
    FrameStream,
    ProtocolError,
    decode_frame,
    encode_frame,
    parse_header,
)
from cache import CspcError, CspcReader  # noqa: E402


def test_protocol_roundtrip():
    binary = bytes((i * 7) & 0xFF for i in range(600000))
    raw = encode_frame(
        "FRAME_RESULT",
        {"frame_index": 42, "positions_encoding": "f32le_xyz", "text": "布料"},
        request_id=0,
        job_id="job_1",
        binary=binary,
        sequence=123,
    )
    header = parse_header(raw[:32])
    assert header.json_len > 0 and header.binary_len == len(binary)
    frame = decode_frame(header, raw[32:])
    assert frame.type == "FRAME_RESULT"
    assert frame.payload["text"] == "布料"
    assert frame.binary == binary

    # Partial streaming delivery
    stream = FrameStream()
    for i in range(0, len(raw), 7777):
        stream.feed(raw[i : i + 7777])
        f = stream.pop_frame()
        if i + 7777 < len(raw):
            assert f is None
        else:
            assert f is not None and f.binary == binary

    # Corrupt CRC, truncated and bad magic are rejected.
    bad_crc = bytearray(raw)
    bad_crc[-1] ^= 0x55
    try:
        decode_frame(parse_header(bytes(bad_crc[:32])), bytes(bad_crc[32:]))
        raise AssertionError("bad crc accepted")
    except ProtocolError:
        pass
    bad_magic = bytearray(raw[:32])
    bad_magic[0] = ord("X")
    try:
        parse_header(bytes(bad_magic))
        raise AssertionError("bad magic accepted")
    except ProtocolError:
        pass
    # Oversized payload rejected by header parser.
    huge = HEADER_STRUCT.pack(MAGIC, 1, 0, 30, 0, 0, 0xFFFFFFFF, 1, 0, 0)
    try:
        parse_header(huge)
        raise AssertionError("oversized header accepted")
    except ProtocolError:
        pass
    # Unknown message type rejected.
    try:
        encode_frame("NOT_A_TYPE", {})
        raise AssertionError("unknown type accepted")
    except ProtocolError:
        pass
    print("[PASS] protocol python: roundtrip, streaming, CRC/magic/limit/type rejection")


def test_cspc_errors():
    # Build a minimal valid cache file in Python matching the C++ layout.
    header_fmt = struct.Struct("<8sII32sQIIiIIIQII32s")
    index_fmt = struct.Struct("<idQIII")
    vertex_count = 4
    frame_bytes = vertex_count * 12
    frame_count = 2
    frame_start = 0
    data_start = 128 + frame_count * 32
    positions = [float(i) for i in range(vertex_count * 3)]
    raw0 = struct.pack("<" + "f" * len(positions), *positions)
    raw1 = struct.pack("<" + "f" * len(positions), *[v + 1.0 for v in positions])
    index = b""
    index += index_fmt.pack(0, 0.0, data_start, frame_bytes, zlib.crc32(raw0) & 0xFFFFFFFF, 0)
    index += index_fmt.pack(1, 1 / 60, data_start + frame_bytes, frame_bytes, zlib.crc32(raw1) & 0xFFFFFFFF, 0)
    header = header_fmt.pack(
        b"CSPC0001", 128, 1, b"0.1.0" + b"\x00" * 27, 1, vertex_count, 2,
        frame_start, frame_count, 60, 1, 128, frame_bytes, 1 << 31, b"\x00" * 32,
    )
    with tempfile.TemporaryDirectory() as td:
        good = Path(td) / "good.cspc"
        good.write_bytes(header + index + raw0 + raw1)
        with CspcReader(str(good)) as r:
            assert r.header["frame_count"] == 2 and r.frame_range == (0, 1)
            arr, t = r.read_frame(1)
            assert abs(t - 1 / 60) < 1e-12 and arr[0] == 1.0 and arr[-1] == positions[-1] + 1.0
            assert not r.has_frame(2)
            before = good.read_bytes()
            progress_seen = []
            summary = r.verify_all(progress=lambda done, total: progress_seen.append((done, total)))
            assert summary["ok"] is True and summary["frame_count"] == 2, summary
            assert summary["frames_checked"] == 2, summary
            assert summary["first_bad_frame"] is None and summary["first_bad_error"] == ""
            assert progress_seen == [(1, 2), (2, 2)], progress_seen
            assert good.read_bytes() == before, "verify_all must be read-only"
            try:
                r.read_frame(2)
                raise AssertionError("missing frame accepted")
            except CspcError as exc:
                assert exc.code == "E_CACHE_MISSING_FRAME"

        # Corrupt frame data -> CRC error, not silently accepted.
        corrupt = Path(td) / "corrupt.cspc"
        b = bytearray(good.read_bytes())
        b[-1] ^= 0xFF
        corrupt.write_bytes(bytes(b))
        with CspcReader(str(corrupt)) as r:
            # Deep verification finds the bad last frame before any frame is read
            # into the Blender mesh.
            bad = r.verify_all()
            assert bad["ok"] is False, bad
            assert bad["frame_count"] == 2 and bad["frames_checked"] == 1, bad
            assert bad["first_bad_frame"] == 1, bad
            assert bad["first_bad_code"] == "E_CACHE_CRC", bad
            assert "[E_CACHE_CRC]" in bad["first_bad_error"]
            assert "frame 1" in bad["first_bad_error"]
            try:
                r.read_frame(1)
                raise AssertionError("corrupt frame accepted")
            except CspcError as exc:
                assert exc.code == "E_CACHE_CRC"
        # A missing frame in the index order is refused at open time (E_CACHE_INVALID).
        # A bad frame in the middle must report the earlier good frames as checked.
        with tempfile.TemporaryDirectory() as td2:
            bad_mid = Path(td2) / "bad_mid.cspc"
            b2 = bytearray(good.read_bytes())
            # Corrupt frame 0's last byte; frame 1 stays valid.
            frame0_last = 128 + 2 * 32 + frame_bytes - 1
            b2[frame0_last] ^= 0x01
            bad_mid.write_bytes(bytes(b2))
            with CspcReader(str(bad_mid)) as r:
                res = r.verify_all()
                assert res["ok"] is False and res["first_bad_frame"] == 0, res
                assert res["frames_checked"] == 0 and res["first_bad_code"] == "E_CACHE_CRC", res

        # Incomplete header -> refused.
        incomplete = Path(td) / "incomplete.cspc"
        b = bytearray(good.read_bytes())
        struct.pack_into("<I", b, 92, 0)  # clear complete flag
        incomplete.write_bytes(bytes(b))
        try:
            CspcReader(str(incomplete))
            raise AssertionError("incomplete cache accepted")
        except CspcError as exc:
            assert exc.code == "E_CACHE_INCOMPLETE"

        # Aborted .tmp is not accepted as final cache.
        tmp = Path(td) / "only.cspc.tmp"
        tmp.write_bytes(header + index + raw0 + raw1)
        try:
            CspcReader(str(tmp))
            raise AssertionError("tmp accepted")
        except CspcError as exc:
            assert exc.code == "E_CACHE_INCOMPLETE", exc.code
    print("[PASS] cspc python: random read, missing frame, CRC, incomplete flag, .tmp rejection, verify_all (good + corrupt middle/last frame)")


if __name__ == "__main__":
    test_protocol_roundtrip()
    test_cspc_errors()
    print("PROTOCOL_CACHE_TESTS_OK")
