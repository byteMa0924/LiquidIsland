"""
Read-only, non-injecting NetEase CloudMusic (cloudmusic.exe) real-time playback probe.
Uses Win32 OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION) + ReadProcessMemory
to read exact playback position (double), total duration (double), play status, and song_id
from cloudmusic.dll — giving millisecond-accurate progress bar & lyric synchronization even
though NetEase CloudMusic's Windows SMTC leaves TimelineProperties at 0.
"""
import ctypes
from ctypes import wintypes
import math
import re
import struct
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

import psutil

kernel32 = ctypes.windll.kernel32

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400
TH32CS_SNAPMODULE = 0x00000008
TH32CS_SNAPMODULE32 = 0x00000010
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class MODULEENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("th32ModuleID", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("GlblcntUsage", wintypes.DWORD),
        ("ProccntUsage", wintypes.DWORD),
        ("modBaseAddr", ctypes.c_void_p),
        ("modBaseSize", wintypes.DWORD),
        ("hModule", wintypes.HMODULE),
        ("szModule", wintypes.WCHAR * 256),
        ("szExePath", wintypes.WCHAR * 260),
    ]


kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.ReadProcessMemory.argtypes = [
    wintypes.HANDLE,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_size_t,
    ctypes.POINTER(ctypes.c_size_t),
]
kernel32.ReadProcessMemory.restype = wintypes.BOOL
kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.Module32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
kernel32.Module32FirstW.restype = wintypes.BOOL
kernel32.Module32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
kernel32.Module32NextW.restype = wintypes.BOOL


# Standard RIP-relative patterns in cloudmusic.dll (64-bit)
AUDIO_PLAYER_PATTERN = (
    "48 8D 0D ? ? ? ? E8 ? ? ? ? 48 8D 0D ? ? ? ? E8 ? ? ? ? 90 "
    "48 8D 0D ? ? ? ? E8 ? ? ? ? 48 8D 05 ? ? ? ? 48 8D A5 ? ? ? ? "
    "5F 5D C3 CC CC CC CC CC 48 89 4C 24 ? 55 57 48 81 EC ? ? ? ? "
    "48 8D 6C 24 ? 48 8D 7C 24"
)
AUDIO_SCHEDULE_PATTERN = "66 0F 2E 0D ? ? ? ? 7A ? 75 ? 66 0F 2E 15"


def _compile_pattern(pat: str) -> re.Pattern:
    parts = []
    for tok in pat.split():
        if tok == "?":
            parts.append(b".")
        else:
            parts.append(re.escape(bytes([int(tok, 16)])))
    return re.compile(b"".join(parts), re.DOTALL)


_RE_PLAYER = _compile_pattern(AUDIO_PLAYER_PATTERN)
_RE_SCHEDULE = _compile_pattern(AUDIO_SCHEDULE_PATTERN)


@dataclass
class NetEasePlaybackState:
    position: float
    duration: float
    is_playing: bool
    song_id: Optional[int]


def _find_module(pid: int, target_name: str) -> Optional[Tuple[int, int]]:
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return None
    try:
        me = MODULEENTRY32W()
        me.dwSize = ctypes.sizeof(MODULEENTRY32W)
        if not kernel32.Module32FirstW(snap, ctypes.byref(me)):
            return None
        target_low = target_name.lower()
        while True:
            if me.szModule.lower() == target_low:
                return int(me.modBaseAddr), int(me.modBaseSize)
            if not kernel32.Module32NextW(snap, ctypes.byref(me)):
                break
    finally:
        kernel32.CloseHandle(snap)
    return None


class NetEaseMemoryReader:
    """Read-only probe for cloudmusic.dll live playback timeline and song_id."""

    def __init__(self):
        self._pid: int = 0
        self._handle: Optional[int] = None
        self._player_ptr: int = 0
        self._schedule_ptr: int = 0
        self._last_attach_attempt: float = 0.0

    def close(self):
        if self._handle:
            try:
                kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None
        self._pid = 0
        self._player_ptr = 0
        self._schedule_ptr = 0

    def _read_bytes(self, handle: int, addr: int, size: int) -> Optional[bytes]:
        if addr <= 0 or size <= 0:
            return None
        buf = ctypes.create_string_buffer(size)
        n_read = ctypes.c_size_t(0)
        ok = kernel32.ReadProcessMemory(
            handle, ctypes.c_void_p(addr), buf, size, ctypes.byref(n_read)
        )
        if not ok or n_read.value < size:
            return None
        return buf.raw[:size]

    def _read_double(self, addr: int) -> Optional[float]:
        raw = self._read_bytes(self._handle, addr, 8)
        if not raw:
            return None
        val = struct.unpack("<d", raw)[0]
        return val if math.isfinite(val) else None

    def _read_int32(self, addr: int) -> Optional[int]:
        raw = self._read_bytes(self._handle, addr, 4)
        if not raw:
            return None
        return struct.unpack("<i", raw)[0]

    def _read_uint64(self, addr: int) -> Optional[int]:
        raw = self._read_bytes(self._handle, addr, 8)
        if not raw:
            return None
        return struct.unpack("<Q", raw)[0]

    def _read_std_string(self, addr: int, max_len: int = 128) -> str:
        # 64-bit MSVC std::string layout: [0..15] buf/ptr, [16..23] size, [24..31] capacity
        raw = self._read_bytes(self._handle, addr, 32)
        if not raw:
            return ""
        size, cap = struct.unpack_from("<QQ", raw, 16)
        if size == 0 or size > max_len or cap < size or cap > 65536:
            return ""
        if cap >= 16:
            ptr = struct.unpack_from("<Q", raw, 0)[0]
            data = self._read_bytes(self._handle, ptr, int(size))
            if not data:
                return ""
        else:
            data = raw[: int(size)]
        return data.decode("utf-8", errors="ignore")

    def _scan_module_for_patterns(self, handle: int, base: int, mod_size: int) -> Optional[Tuple[int, int]]:
        # Read cloudmusic.dll in chunks (with overlap for pattern boundary safety)
        chunk_size = 4 * 1024 * 1024
        overlap = 128
        max_bytes = min(mod_size, 64 * 1024 * 1024)
        player_matches: List[int] = []
        sched_matches: List[int] = []

        offset = 0
        while offset < max_bytes:
            read_len = min(chunk_size, max_bytes - offset)
            buf = self._read_bytes(handle, base + offset, read_len)
            if buf:
                for m in _RE_PLAYER.finditer(buf):
                    addr = base + offset + m.start()
                    if addr not in player_matches:
                        player_matches.append(addr)
                for m in _RE_SCHEDULE.finditer(buf):
                    addr = base + offset + m.start()
                    if addr not in sched_matches:
                        sched_matches.append(addr)
            if len(player_matches) > 1 or len(sched_matches) > 1:
                break
            if offset + read_len >= max_bytes:
                break
            offset += read_len - overlap

        if len(player_matches) != 1 or len(sched_matches) != 1:
            return None

        def resolve_rip(match_addr: int, disp_off: int) -> int:
            raw = self._read_bytes(handle, match_addr + disp_off, 4)
            if not raw:
                return 0
            disp = struct.unpack("<i", raw)[0]
            return match_addr + disp_off + 4 + disp

        player_ptr = resolve_rip(player_matches[0], 3)
        sched_ptr = resolve_rip(sched_matches[0], 4)
        if player_ptr <= 0 or sched_ptr <= 0:
            return None
        return player_ptr, sched_ptr

    def _try_attach(self) -> bool:
        now = time.monotonic()
        if now - self._last_attach_attempt < 3.0:
            return False
        self._last_attach_attempt = now
        self.close()

        candidates: List[int] = []
        try:
            for proc in psutil.process_iter(["pid", "name"]):
                if (proc.info.get("name") or "").lower() == "cloudmusic.exe":
                    candidates.append(int(proc.info["pid"]))
        except Exception:
            return False

        for pid in candidates[:8]:
            mod = _find_module(pid, "cloudmusic.dll")
            if not mod:
                continue
            handle = kernel32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)
            if not handle:
                continue
            try:
                ptrs = self._scan_module_for_patterns(handle, mod[0], mod[1])
                if ptrs:
                    self._pid = pid
                    self._handle = handle
                    self._player_ptr, self._schedule_ptr = ptrs
                    # Verify we can read a valid status or schedule before committing
                    st = self._read_once()
                    if st is not None:
                        return True
                    self.close()
                else:
                    kernel32.CloseHandle(handle)
            except Exception:
                try:
                    kernel32.CloseHandle(handle)
                except Exception:
                    pass
                self.close()
        return False

    def _read_once(self) -> Optional[NetEasePlaybackState]:
        if not self._handle or not self._player_ptr or not self._schedule_ptr:
            return None
        pos = self._read_double(self._schedule_ptr)
        if pos is None or pos < 0.0 or pos > 86400.0:
            return None
        dur = self._read_double(self._player_ptr + 0xA8)
        if dur is None or dur < 0.0 or dur > 86400.0:
            dur = 0.0
        status = self._read_int32(self._player_ptr + 0x60)
        if status is None or status not in (0, 1, 2, 3, 4):
            return None

        song_id: Optional[int] = None
        info_ptr = self._read_uint64(self._player_ptr + 0x50)
        if info_ptr:
            s = self._read_std_string(info_ptr + 0x10, 128)
            if s:
                head = s.split("_", 1)[0].strip()
                if head.isdigit() and 1 <= len(head) <= 20:
                    song_id = int(head)

        return NetEasePlaybackState(
            position=pos,
            duration=dur,
            is_playing=(status == 1),
            song_id=song_id,
        )

    def read(self) -> Optional[NetEasePlaybackState]:
        """Return live NetEase playback state or None if unavailable."""
        if self._handle:
            st = self._read_once()
            if st is not None:
                return st
            # Process exited or restarted
            self.close()
        if self._try_attach():
            return self._read_once()
        return None

    def __del__(self):
        self.close()
