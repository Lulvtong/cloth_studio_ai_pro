"""Reader for Cloth Studio AI Pro .cspc v1 frame cache (see docs/02_通信协议草案_v0.1.md)."""
from __future__ import annotations

import array
import bisect
import os
import struct
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

CACHE_MAGIC = b"CSPC0001"
CACHE_VERSION = 1
HEADER_SIZE = 128
INDEX_ENTRY_SIZE = 32
COMPLETE_FLAG = 1 << 31

HEADER_STRUCT = struct.Struct("<8sII32sQIIiIIIQII32s")
INDEX_STRUCT = struct.Struct("<idQIII")


class CspcError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


@dataclass
class FrameIndex:
    frame_index: int
    sim_time: float
    data_offset: int
    data_size: int
    crc32: int
    flags: int


class CspcReader:
    def __init__(self, path: str) -> None:
        self.path = str(path)
        self._file = None
        self.header: Dict[str, object] = {}
        self.index: List[FrameIndex] = []
        self._frame_indices: List[int] = []
        self._open()

    def _open(self) -> None:
        if self.path.endswith(".tmp"):
            raise CspcError("E_CACHE_INCOMPLETE", "temporary .tmp cache file is not a valid final cache")
        try:
            fh = open(self.path, "rb")
        except OSError as exc:
            raise CspcError("E_CACHE_IO", f"cannot open cache file: {exc}") from exc
        try:
            raw = fh.read(HEADER_SIZE)
            if len(raw) != HEADER_SIZE:
                raise CspcError("E_CACHE_INVALID", "cache file is smaller than 128-byte header")
            (
                magic,
                header_size,
                cache_version,
                engine_version_raw,
                topology_version,
                vertex_count,
                triangle_count,
                frame_start,
                frame_count,
                fps_num,
                fps_den,
                index_offset,
                frame_bytes,
                flags,
                params_sha256,
            ) = HEADER_STRUCT.unpack(raw)
            if magic != CACHE_MAGIC:
                raise CspcError("E_CACHE_INVALID", f"bad cache magic: {magic!r}")
            if header_size != HEADER_SIZE or cache_version != CACHE_VERSION:
                raise CspcError(
                    "E_CACHE_VERSION",
                    f"unsupported cache header_size={header_size} version={cache_version}",
                )
            if (flags & COMPLETE_FLAG) == 0:
                raise CspcError("E_CACHE_INCOMPLETE", "cache is missing completion flag (crashed write?)")
            if vertex_count <= 0 or frame_count <= 0 or frame_count > 10_000_000:
                raise CspcError("E_CACHE_INVALID", "invalid vertex_count/frame_count in cache header")
            if frame_bytes != vertex_count * 3 * 4:
                raise CspcError("E_CACHE_INVALID", "frame_bytes does not match vertex_count")
            if fps_num <= 0 or fps_den <= 0:
                raise CspcError("E_CACHE_INVALID", "invalid frame rate in cache header")
            file_size = os.fstat(fh.fileno()).st_size
            index_bytes = frame_count * INDEX_ENTRY_SIZE
            if index_offset < HEADER_SIZE or index_offset + index_bytes > file_size:
                raise CspcError("E_CACHE_INVALID", "index table extends beyond cache file")
            fh.seek(index_offset)
            index_raw = fh.read(index_bytes)
            if len(index_raw) != index_bytes:
                raise CspcError("E_CACHE_INVALID", "truncated cache index")
            entries: List[FrameIndex] = []
            prev_end = index_offset + index_bytes
            for i in range(frame_count):
                frame_index, sim_time, data_offset, data_size, crc, eflags = INDEX_STRUCT.unpack_from(
                    index_raw, i * INDEX_ENTRY_SIZE
                )
                if frame_index != frame_start + i:
                    raise CspcError("E_CACHE_INVALID", "non-sequential frame index in cache")
                if data_size != frame_bytes or data_offset < prev_end or data_offset + data_size > file_size:
                    raise CspcError("E_CACHE_INVALID", f"frame {frame_index} points outside cache data area")
                entries.append(FrameIndex(frame_index, sim_time, data_offset, data_size, crc, eflags))
                prev_end = data_offset + data_size
            engine_version = engine_version_raw.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
            self.header = {
                "magic": magic,
                "header_size": header_size,
                "cache_version": cache_version,
                "engine_version": engine_version,
                "topology_version": topology_version,
                "vertex_count": vertex_count,
                "triangle_count": triangle_count,
                "frame_start": frame_start,
                "frame_count": frame_count,
                "fps_num": fps_num,
                "fps_den": fps_den,
                "index_offset": index_offset,
                "frame_bytes": frame_bytes,
                "flags": flags,
                "params_sha256": params_sha256.hex(),
            }
            self.index = entries
            self._frame_indices = [e.frame_index for e in entries]
            self._file = fh
        except Exception:
            fh.close()
            raise

    @property
    def frame_range(self) -> Tuple[int, int]:
        return int(self.header["frame_start"]), int(self.header["frame_start"]) + int(self.header["frame_count"]) - 1

    def has_frame(self, frame_index: int) -> bool:
        pos = bisect.bisect_left(self._frame_indices, int(frame_index))
        return pos < len(self._frame_indices) and self._frame_indices[pos] == int(frame_index)

    def read_frame(self, frame_index: int) -> Tuple[array.array, float]:
        if self._file is None:
            raise CspcError("E_CACHE_IO", "cache is closed")
        idx = int(frame_index)
        pos = bisect.bisect_left(self._frame_indices, idx)
        if pos >= len(self._frame_indices) or self._frame_indices[pos] != idx:
            raise CspcError(
                "E_CACHE_MISSING_FRAME",
                f"frame {idx} is not in cache range {self.frame_range[0]}..{self.frame_range[1]}",
            )
        entry = self.index[pos]
        self._file.seek(entry.data_offset)
        raw = self._file.read(entry.data_size)
        if len(raw) != entry.data_size:
            raise CspcError("E_CACHE_IO", f"truncated frame {idx}")
        actual_crc = zlib.crc32(raw) & 0xFFFFFFFF
        if actual_crc != entry.crc32:
            raise CspcError(
                "E_CACHE_CRC",
                f"CRC mismatch for frame {idx}: expected 0x{entry.crc32:08x}, got 0x{actual_crc:08x}",
            )
        arr = array.array("f")
        arr.frombytes(raw)
        if sys.byteorder != "little":
            arr.byteswap()
        return arr, entry.sim_time

    def verify_all(self, progress=None) -> Dict[str, object]:
        """Read every frame once and validate frame number, size and CRC32.

        Read-only: never writes the Blender mesh and never deletes the file.
        Each frame buffer is released before the next frame, so memory use stays
        bounded by one frame. Returns a summary dict; a corrupt frame is
        reported (not raised) with its frame number and CRC/code details.
        """
        if self._file is None:
            raise CspcError("E_CACHE_IO", "cache is closed")
        total = len(self.index)
        frame_bytes = int(self.header["frame_bytes"])
        frame_start = int(self.header["frame_start"])
        result: Dict[str, object] = {
            "frame_count": total,
            "frames_checked": 0,
            "ok": True,
            "first_bad_frame": None,
            "first_bad_error": "",
            "first_bad_code": "",
            "first_bad_message": "",
        }
        fh = self._file
        for pos, entry in enumerate(self.index):
            expected_frame = frame_start + pos
            code = ""
            message = ""
            if entry.frame_index != expected_frame:
                code = "E_CACHE_INVALID"
                message = (
                    f"non-sequential frame index in cache: expected {expected_frame}, "
                    f"got {entry.frame_index}"
                )
            elif entry.data_size != frame_bytes:
                code = "E_CACHE_INVALID"
                message = f"frame {entry.frame_index} data size mismatch"
            else:
                raw = b""
                try:
                    fh.seek(entry.data_offset)
                    raw = fh.read(entry.data_size)
                except OSError as exc:
                    code = "E_CACHE_IO"
                    message = f"cannot read frame {entry.frame_index}: {exc}"
                if not code:
                    if len(raw) != entry.data_size:
                        code = "E_CACHE_IO"
                        message = f"truncated frame {entry.frame_index}"
                    else:
                        actual_crc = zlib.crc32(raw) & 0xFFFFFFFF
                        if actual_crc != entry.crc32:
                            code = "E_CACHE_CRC"
                            message = (
                                f"CRC mismatch for frame {entry.frame_index}: "
                                f"expected 0x{entry.crc32:08x}, got 0x{actual_crc:08x}"
                            )
                del raw
            if code:
                result["ok"] = False
                result["first_bad_frame"] = entry.frame_index
                result["first_bad_error"] = f"[{code}] {message}"
                result["first_bad_code"] = code
                result["first_bad_message"] = message
                return result
            result["frames_checked"] = pos + 1
            if progress is not None:
                progress(pos + 1, total)
        return result

    def close(self) -> None:
        fh = self._file
        self._file = None
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass

    def __enter__(self) -> "CspcReader":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
