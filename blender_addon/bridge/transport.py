"""Local transport for engine <-> Blender plugin.

Windows: named pipe via Win32 CreateFileW / PeekNamedPipe / ReadFile / WriteFile
(ctypes; avoids the CRT EINVAL failure of os.write on named pipes).
Linux/macOS: Unix Domain Socket.

The transport is byte-stream only; framing/decoding lives in protocol.py.
"""
from __future__ import annotations

import errno
import os
import select
import socket
import time
from typing import Optional

from .protocol import Frame, FrameStream, ProtocolError


class TransportClosed(OSError):
    pass


class BaseTransport:
    def __init__(self) -> None:
        self._stream = FrameStream()

    def read_some(self, timeout: Optional[float]) -> Optional[bytes]:
        raise NotImplementedError

    def sendall(self, data: bytes) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def recv_frame(self, timeout: Optional[float] = 0.5) -> Optional[Frame]:
        """Return a decoded frame, or None when timeout elapses before a frame is ready."""
        frame = self._stream.pop_frame()
        if frame is not None:
            return frame
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        while True:
            if deadline is not None:
                remain = deadline - time.monotonic()
                if remain <= 0.0:
                    return None
            else:
                remain = None
            chunk = self.read_some(remain)
            if chunk is None:
                return None
            if chunk == b"":
                raise TransportClosed("peer closed the connection")
            self._stream.feed(chunk)
            frame = self._stream.pop_frame()
            if frame is not None:
                return frame


class UnixSocketTransport(BaseTransport):
    def __init__(self, sock: socket.socket) -> None:
        super().__init__()
        self._sock: Optional[socket.socket] = sock

    @classmethod
    def connect(cls, path: str, timeout: float) -> "UnixSocketTransport":
        deadline = time.monotonic() + timeout
        last_err: Optional[OSError] = None
        while True:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                sock.connect(path)
                sock.setblocking(False)
                return cls(sock)
            except OSError as exc:
                last_err = exc
                sock.close()
            if time.monotonic() >= deadline:
                raise TimeoutError(f"cannot connect to engine socket {path}: {last_err}")
            time.sleep(0.03)

    def read_some(self, timeout: Optional[float]) -> Optional[bytes]:
        sock = self._sock
        if sock is None:
            raise TransportClosed("socket closed")
        wait = 0.0 if timeout is None else max(0.0, timeout)
        # Blocking wait when timeout is None; otherwise bound by wait.
        try:
            r, _, _ = select.select([sock], [], [], None if timeout is None else wait)
        except (OSError, ValueError) as exc:
            raise TransportClosed("socket closed while reading") from exc
        if not r:
            return None
        try:
            data = sock.recv(65536)
        except BlockingIOError:
            return None
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                return None
            raise TransportClosed(str(exc)) from exc
        if data == b"":
            raise TransportClosed("engine closed socket")
        return data

    def sendall(self, data: bytes) -> None:
        sock = self._sock
        if sock is None:
            raise TransportClosed("socket closed")
        try:
            view = memoryview(data)
            total = 0
            while total < len(view):
                try:
                    n = sock.send(view[total:])
                    if n == 0:
                        raise TransportClosed("socket send returned 0")
                    total += n
                except BlockingIOError:
                    select.select([], [sock], [], 1.0)
        except (OSError, ValueError) as exc:
            raise TransportClosed(str(exc)) from exc

    def close(self) -> None:
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_FILE_ATTRIBUTE_NORMAL = 0x80
_ERROR_INVALID_HANDLE = 6
_ERROR_FILE_NOT_FOUND = 2
_ERROR_BROKEN_PIPE = 109
_ERROR_SEM_TIMEOUT = 121
_ERROR_BAD_PIPE = 230
_ERROR_PIPE_BUSY = 231
_ERROR_NO_DATA = 232
_ERROR_PIPE_NOT_CONNECTED = 233
_PIPE_CLOSED_ERRORS = {
    _ERROR_INVALID_HANDLE, _ERROR_BROKEN_PIPE, _ERROR_BAD_PIPE,
    _ERROR_NO_DATA, _ERROR_PIPE_NOT_CONNECTED, _ERROR_SEM_TIMEOUT,
}


class _Win32PipeAPI:
    """Thin ctypes wrapper around the Win32 named-pipe API (imported lazily)."""

    def __init__(self) -> None:
        import ctypes

        self.ctypes = ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._k32 = k32
        self.CreateFileW = k32.CreateFileW
        self.CreateFileW.argtypes = [
            ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
        ]
        self.CreateFileW.restype = ctypes.c_void_p
        self.CloseHandle = k32.CloseHandle
        self.CloseHandle.argtypes = [ctypes.c_void_p]
        self.CloseHandle.restype = ctypes.c_int
        self.PeekNamedPipe = k32.PeekNamedPipe
        self.PeekNamedPipe.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
        ]
        self.PeekNamedPipe.restype = ctypes.c_int
        self.ReadFile = k32.ReadFile
        self.ReadFile.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
        ]
        self.ReadFile.restype = ctypes.c_int
        self.WriteFile = k32.WriteFile
        self.WriteFile.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
        ]
        self.WriteFile.restype = ctypes.c_int
        self.WaitNamedPipeW = k32.WaitNamedPipeW
        self.WaitNamedPipeW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
        self.WaitNamedPipeW.restype = ctypes.c_int
        self._invalid_handle = ctypes.c_void_p(-1).value

    def last_error(self) -> int:
        return int(self.ctypes.get_last_error())

    def invalid_handle(self) -> int:
        return int(self._invalid_handle or 0)

    def format_error(self, code: int) -> str:
        try:
            text = self.ctypes.FormatError(code)
            if text:
                return str(text).strip()
        except Exception:
            pass
        return f"Win32 error {code}"


_win32_api_singleton = None


def _get_win32_api() -> _Win32PipeAPI:
    global _win32_api_singleton
    if _win32_api_singleton is None:
        _win32_api_singleton = _Win32PipeAPI()
    return _win32_api_singleton


class WindowsPipeTransport(BaseTransport):
    """Windows named-pipe transport backed by Win32 ReadFile/WriteFile.

    Python's os.open/os.write go through the C runtime on Windows and fail with
    EINVAL when writing to a byte-mode named pipe; using kernel32 directly is
    the supported path. Reads poll PeekNamedPipe so the reader thread can be
    stopped promptly without blocking inside ReadFile.
    """

    def __init__(self, handle: int, api: Optional[_Win32PipeAPI] = None) -> None:
        super().__init__()
        self._handle: Optional[int] = int(handle)
        self._api = api or _get_win32_api()

    @classmethod
    def connect(cls, path: str, timeout: float) -> "WindowsPipeTransport":
        api = _get_win32_api()
        ct = api.ctypes
        deadline = time.monotonic() + max(0.0, timeout)
        last_code = 0
        while True:
            handle = api.CreateFileW(
                path,
                _GENERIC_READ | _GENERIC_WRITE,
                0,
                None,
                _OPEN_EXISTING,
                _FILE_ATTRIBUTE_NORMAL,
                None,
            )
            if handle not in (None, 0, api.invalid_handle()):
                return cls(handle, api)
            last_code = api.last_error()
            now = time.monotonic()
            if now >= deadline:
                raise TimeoutError(
                    f"cannot open engine pipe {path}: {api.format_error(last_code)} "
                    f"(Win32 error {last_code})"
                )
            if last_code == _ERROR_PIPE_BUSY:
                api.WaitNamedPipeW(path, 50)
            else:
                time.sleep(min(0.03, max(0.0, deadline - now)))

    def read_some(self, timeout: Optional[float]) -> Optional[bytes]:
        api = self._api
        ct = api.ctypes
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        while True:
            handle = self._handle
            if handle is None:
                raise TransportClosed("pipe closed")
            avail = ct.c_uint32(0)
            ok = api.PeekNamedPipe(handle, None, 0, None, ct.byref(avail), None)
            if not ok:
                code = api.last_error()
                if code in _PIPE_CLOSED_ERRORS:
                    raise TransportClosed(f"engine closed pipe: {api.format_error(code)}")
                raise TransportClosed(f"PeekNamedPipe failed: {api.format_error(code)} (Win32 error {code})")
            if avail.value > 0:
                n = min(65536, int(avail.value))
                buf = ct.create_string_buffer(n)
                nread = ct.c_uint32(0)
                ok = api.ReadFile(handle, buf, n, ct.byref(nread), None)
                if not ok:
                    code = api.last_error()
                    raise TransportClosed(f"ReadFile failed: {api.format_error(code)} (Win32 error {code})")
                if nread.value == 0:
                    raise TransportClosed("engine closed pipe")
                return buf.raw[: nread.value]
            if deadline is not None:
                remain = deadline - time.monotonic()
                if remain <= 0.0:
                    return None
                time.sleep(min(0.002, remain))
            else:
                time.sleep(0.002)

    def sendall(self, data: bytes) -> None:
        api = self._api
        ct = api.ctypes
        view = memoryview(data)
        total = 0
        while total < len(view):
            handle = self._handle
            if handle is None:
                raise TransportClosed("pipe closed")
            chunk = bytes(view[total: total + 65536])
            buf = ct.create_string_buffer(chunk, len(chunk))
            written = ct.c_uint32(0)
            ok = api.WriteFile(handle, buf, len(chunk), ct.byref(written), None)
            if not ok:
                code = api.last_error()
                raise TransportClosed(f"WriteFile failed: {api.format_error(code)} (Win32 error {code})")
            if written.value <= 0:
                raise TransportClosed("pipe write returned 0 bytes")
            total += int(written.value)

    def close(self) -> None:
        handle = self._handle
        self._handle = None
        if handle is not None:
            try:
                self._api.CloseHandle(handle)
            except Exception:
                pass


def connect_transport(channel: str, timeout: float = 15.0) -> BaseTransport:
    if os.name == "nt" or channel.startswith("\\\\.\\pipe\\"):
        return WindowsPipeTransport.connect(channel, timeout)
    return UnixSocketTransport.connect(channel, timeout)
