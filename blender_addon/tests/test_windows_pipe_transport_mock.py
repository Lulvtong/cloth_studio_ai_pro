"""Platform-independent mock test for WindowsPipeTransport's Win32 call logic.

The real Win32 calls cannot run on Linux; this test replaces the ctypes API
with a fake kernel32-like object so framing, chunked WriteFile, PeekNamedPipe
polling, timeout and close paths are still exercised by CI.
"""
from __future__ import annotations

import ctypes
import sys
import time
from pathlib import Path

ADDON_DIR = Path(__file__).resolve().parents[1]
if str(ADDON_DIR) not in sys.path:
    sys.path.insert(0, str(ADDON_DIR))

import bridge.transport as tr  # noqa: E402
from bridge.protocol import decode_frame, encode_frame, parse_header  # noqa: E402


class FakeAPI:
    def __init__(self):
        self.ctypes = ctypes
        self.inbound = bytearray()
        self.outbound = bytearray()
        self.closed = False
        self.created_paths = []
        self.connect_attempts = 0
        self.last_err = 0
        self.max_write = 7  # force partial WriteFile writes
        self.broken = False

    # Fake Win32 calls receive ctypes objects created with byref(c_uint32(0)).
    @staticmethod
    def _set_out(arg, value):
        arg._obj.value = value

    def CreateFileW(self, path, access, share, sec, disp, flags, tmpl):
        self.created_paths.append(path)
        self.connect_attempts += 1
        if self.connect_attempts == 1:
            self.last_err = 231  # ERROR_PIPE_BUSY
            return None
        self.last_err = 0
        return 0x1234

    def WaitNamedPipeW(self, path, ms):
        return 1

    def CloseHandle(self, handle):
        self.closed = True
        return 1

    def PeekNamedPipe(self, handle, a, b, c, lp_total, e):
        if self.broken:
            self.last_err = 109  # ERROR_BROKEN_PIPE
            return 0
        self.last_err = 0
        self._set_out(lp_total, len(self.inbound))
        return 1

    def ReadFile(self, handle, buf, n, lp_read, overlapped):
        if self.broken:
            self.last_err = 109
            return 0
        take = min(int(n), len(self.inbound))
        data = bytes(self.inbound[:take])
        del self.inbound[:take]
        ctypes.memmove(ctypes.addressof(buf), data, take)
        self._set_out(lp_read, take)
        return 1

    def WriteFile(self, handle, buf, n, lp_written, overlapped):
        if self.broken:
            self.last_err = 232  # ERROR_NO_DATA
            return 0
        raw = ctypes.string_at(ctypes.addressof(buf), int(n))
        take = min(len(raw), self.max_write)
        self.outbound.extend(raw[:take])
        self._set_out(lp_written, take)
        return 1

    def last_error(self):
        return self.last_err

    def invalid_handle(self):
        return (1 << 64) - 1

    def format_error(self, code):
        return f"fake error {code}"


def test_connect_and_roundtrip():
    fake = FakeAPI()
    old = tr._win32_api_singleton
    tr._win32_api_singleton = fake
    try:
        t = tr.WindowsPipeTransport.connect(r"\\.\pipe\csp_test", timeout=1.0)
        assert fake.connect_attempts == 2, fake.connect_attempts
        assert fake.created_paths[0] == r"\\.\pipe\csp_test"

        binary = bytes((i * 13) & 0xFF for i in range(200000))
        raw = encode_frame("FRAME_RESULT", {"frame_index": 5, "positions_encoding": "f32le_xyz"},
                           binary=binary, request_id=3, job_id="j1", sequence=1)
        t.sendall(raw)
        assert bytes(fake.outbound) == raw, (len(fake.outbound), len(raw))
        assert len(raw) > fake.max_write * 10  # confirms WriteFile chunk loop

        # Feed response in several chunks with gaps.
        reply = encode_frame("STATE", {"state": "PAUSED"}, request_id=0)
        fake.inbound.extend(reply[:10])
        assert t.recv_frame(timeout=0.02) is None
        fake.inbound.extend(reply[10:])
        frame = t.recv_frame(timeout=0.5)
        assert frame is not None and frame.type == "STATE" and frame.payload["state"] == "PAUSED"

        # No data -> read_some timeout returns None promptly.
        t0 = time.monotonic()
        assert t.read_some(0.05) is None
        assert 0.03 <= time.monotonic() - t0 < 0.4

        # Broken pipe maps to TransportClosed (reader loop handles it).
        fake.broken = True
        try:
            t.recv_frame(timeout=0.1)
            raise AssertionError("broken pipe not detected")
        except tr.TransportClosed:
            pass
        t.close()
        assert fake.closed
        try:
            t.sendall(b"x")
            raise AssertionError("closed transport accepted write")
        except tr.TransportClosed:
            pass
    finally:
        tr._win32_api_singleton = old
    print("[PASS] windows pipe mock: connect retry, chunked WriteFile, PeekNamedPipe read, timeout, broken/closed")


def test_connect_timeout():
    class NeverAPI(FakeAPI):
        def CreateFileW(self, *a):
            self.last_err = 2  # ERROR_FILE_NOT_FOUND
            return None

        def WaitNamedPipeW(self, path, ms):
            return 0

    fake = NeverAPI()
    old = tr._win32_api_singleton
    tr._win32_api_singleton = fake
    try:
        t0 = time.monotonic()
        try:
            tr.WindowsPipeTransport.connect(r"\\.\pipe\missing", timeout=0.08)
            raise AssertionError("missing pipe accepted")
        except TimeoutError as exc:
            assert "fake error 2" in str(exc)
        assert time.monotonic() - t0 < 0.6
    finally:
        tr._win32_api_singleton = old
    print("[PASS] windows pipe mock: missing pipe timeout with Win32 error detail")


if __name__ == "__main__":
    test_connect_and_roundtrip()
    test_connect_timeout()
    print("WINDOWS_PIPE_MOCK_TESTS_OK")
