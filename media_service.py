"""
Native Windows SMTC Media Controller + NetEase Cloud Music Synced LRC Lyrics + CoreAudio Volume.
"""
import asyncio
import json
import re
import subprocess
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import List, Optional, Tuple


@dataclass
class MediaState:
    active: bool = False
    is_playing: bool = False
    title: str = ""
    artist: str = ""
    app_id: str = ""
    position: float = 0.0
    duration: float = 0.0
    last_sync_ts: float = 0.0
    thumbnail_bytes: Optional[bytes] = None
    track_key: str = ""
    lyric_line: str = ""
    next_lyric_line: str = ""
    has_lyrics: bool = False

    def live_position(self) -> float:
        if not self.active:
            return 0.0
        pos = self.position
        if self.is_playing and self.last_sync_ts > 0:
            pos += (time.monotonic() - self.last_sync_ts)
        if self.duration > 0:
            pos = max(0.0, min(self.duration, pos))
        return max(0.0, pos)


class LyricManager:
    """Fetches and caches synced LRC lyrics from NetEase Cloud Music (with LRCLIB fallback)."""

    LRC_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:\.(\d{1,3}))?\]")

    def __init__(self):
        self._lock = threading.Lock()
        self._cache: dict[str, List[Tuple[float, str]]] = {}
        self._inflight: set[str] = set()

    def request_lyrics(self, track_key: str, title: str, artist: str):
        if not title:
            return
        with self._lock:
            if track_key in self._cache or track_key in self._inflight:
                return
            self._inflight.add(track_key)
        threading.Thread(
            target=self._fetch_worker,
            args=(track_key, title, artist),
            daemon=True,
        ).start()

    def get_line(self, track_key: str, pos_sec: float) -> Tuple[str, str, bool]:
        with self._lock:
            lines = self._cache.get(track_key)
        if not lines:
            return "", "", False

        # Slight +0.25s lead feels snappier visually
        t = pos_sec + 0.25
        idx = -1
        for i, (ts, _txt) in enumerate(lines):
            if ts <= t:
                idx = i
            else:
                break
        if idx < 0:
            return lines[0][1], (lines[1][1] if len(lines) > 1 else ""), True
        cur = lines[idx][1]
        nxt = lines[idx + 1][1] if idx + 1 < len(lines) else ""
        return cur, nxt, True

    def _fetch_worker(self, track_key: str, title: str, artist: str):
        parsed: List[Tuple[float, str]] = []
        try:
            lrc_text = self._fetch_netease(title, artist)
            if not lrc_text:
                lrc_text = self._fetch_lrclib(title, artist)
            if lrc_text:
                parsed = self._parse_lrc(lrc_text)
        except Exception:
            parsed = []
        finally:
            with self._lock:
                self._cache[track_key] = parsed
                self._inflight.discard(track_key)

    def _http_json(self, url: str, headers: dict, timeout: float = 6.0):
        # Use Windows built-in curl.exe (SChannel TLS) to avoid PyQt6 vs Python OpenSSL DLL conflicts
        cmd = ["curl.exe", "-sL", "--max-time", str(int(timeout))]
        for k, v in headers.items():
            cmd.extend(["-H", f"{k}: {v}"])
        cmd.append(url)
        res = subprocess.run(
            cmd,
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            timeout=timeout + 2,
        )
        if res.returncode != 0 or not res.stdout:
            return {}
        return json.loads(res.stdout.decode("utf-8", errors="ignore"))

    def _fetch_netease(self, title: str, artist: str) -> str:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Referer": "https://music.163.com/",
        }
        query = f"{title} {artist}".strip()
        q = urllib.parse.quote(query)
        search_url = f"https://music.163.com/api/search/get/web?s={q}&type=1&limit=5"
        data = self._http_json(search_url, headers)
        songs = (data.get("result") or {}).get("songs") or []
        if not songs and artist:
            # Retry with title only
            q2 = urllib.parse.quote(title.strip())
            data = self._http_json(f"https://music.163.com/api/search/get/web?s={q2}&type=1&limit=5", headers)
            songs = (data.get("result") or {}).get("songs") or []
        if not songs:
            return ""

        # Pick best matching song
        song_id = songs[0].get("id")
        artist_low = artist.lower().strip()
        if artist_low:
            for s in songs:
                s_artists = " ".join(a.get("name", "") for a in (s.get("artists") or [])).lower()
                if artist_low in s_artists or any(tok in s_artists for tok in artist_low.split("/") if tok.strip()):
                    song_id = s.get("id")
                    break
        if not song_id:
            return ""

        lyric_url = f"https://music.163.com/api/song/lyric?id={song_id}&lv=1&tv=-1"
        ldata = self._http_json(lyric_url, headers)
        return ((ldata.get("lrc") or {}).get("lyric")) or ""

    def _fetch_lrclib(self, title: str, artist: str) -> str:
        headers = {"User-Agent": "LiquidIsland/1.0"}
        params = urllib.parse.urlencode({"track_name": title, "artist_name": artist})
        url = f"https://lrclib.net/api/get?{params}"
        data = self._http_json(url, headers)
        return data.get("syncedLyrics") or ""

    def _parse_lrc(self, raw: str) -> List[Tuple[float, str]]:
        out: List[Tuple[float, str]] = []
        for line in raw.splitlines():
            matches = list(self.LRC_RE.finditer(line))
            if not matches:
                continue
            text = self.LRC_RE.sub("", line).strip()
            if not text:
                continue
            for m in matches:
                mins = int(m.group(1))
                secs = int(m.group(2))
                frac_str = m.group(3) or "0"
                frac = int(frac_str) / (10 ** len(frac_str))
                out.append((mins * 60.0 + secs + frac, text))
        out.sort(key=lambda x: x[0])
        return out


class SMTCWorker:
    """Background asyncio thread bridging Windows SMTC to Qt UI."""

    def __init__(self):
        self._lock = threading.Lock()
        self._state = MediaState()
        self._lyrics = LyricManager()
        self._cmd_queue: Optional[asyncio.Queue] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop = False
        self._last_thumb_key = ""
        self._cached_thumb: Optional[bytes] = None
        self._thread = threading.Thread(target=self._run_thread, daemon=True)
        self._thread.start()

    def get_state(self) -> MediaState:
        with self._lock:
            st = MediaState(
                active=self._state.active,
                is_playing=self._state.is_playing,
                title=self._state.title,
                artist=self._state.artist,
                app_id=self._state.app_id,
                position=self._state.position,
                duration=self._state.duration,
                last_sync_ts=self._state.last_sync_ts,
                thumbnail_bytes=self._state.thumbnail_bytes,
                track_key=self._state.track_key,
            )
        if st.active and st.track_key:
            cur, nxt, has = self._lyrics.get_line(st.track_key, st.live_position())
            st.lyric_line = cur
            st.next_lyric_line = nxt
            st.has_lyrics = has
        return st

    def send_command(self, cmd: str, arg: float = 0.0):
        if self._loop and self._cmd_queue:
            self._loop.call_soon_threadsafe(self._cmd_queue.put_nowait, (cmd, arg))

    def stop(self):
        self._stop = True

    def _run_thread(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._cmd_queue = asyncio.Queue()
        try:
            self._loop.run_until_complete(self._main_loop())
        except Exception:
            pass

    async def _main_loop(self):
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as SessionManager,
            GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
        )
        from winrt.windows.storage.streams import DataReader

        manager = await SessionManager.request_async()

        def pick_session():
            sessions = list(manager.get_sessions())
            if not sessions:
                return manager.get_current_session()
            # 1. Playing NetEase Cloud Music
            for s in sessions:
                aid = (s.source_app_user_model_id or "").lower()
                if "cloudmusic" in aid and s.get_playback_info().playback_status == PlaybackStatus.PLAYING:
                    return s
            # 2. Any currently playing session
            for s in sessions:
                if s.get_playback_info().playback_status == PlaybackStatus.PLAYING:
                    return s
            # 3. NetEase Cloud Music even if paused
            for s in sessions:
                aid = (s.source_app_user_model_id or "").lower()
                if "cloudmusic" in aid:
                    return s
            return manager.get_current_session()

        while not self._stop:
            session = pick_session()

            # Drain any pending user commands first
            while not self._cmd_queue.empty():
                cmd, arg = self._cmd_queue.get_nowait()
                if session:
                    try:
                        if cmd == "toggle":
                            await session.try_toggle_play_pause_async()
                        elif cmd == "next":
                            await session.try_skip_next_async()
                        elif cmd == "prev":
                            await session.try_skip_previous_async()
                        elif cmd == "seek":
                            # WinRT expects 100-nanosecond ticks
                            await session.try_change_playback_position_async(int(arg * 10_000_000))
                    except Exception:
                        pass

            if not session:
                with self._lock:
                    self._state = MediaState(active=False)
                await asyncio.sleep(0.45)
                continue

            try:
                pb = session.get_playback_info()
                is_playing = pb.playback_status == PlaybackStatus.PLAYING
                props = await session.try_get_media_properties_async()
                title = (props.title or "").strip() if props else ""
                artist = (props.artist or "").strip() if props else ""
                app_id = session.source_app_user_model_id or ""
                track_key = f"{title}||{artist}"

                tl = session.get_timeline_properties()
                pos_sec = 0.0
                dur_sec = 0.0
                if tl:
                    try:
                        pos_sec = tl.position.total_seconds()
                        dur_sec = tl.end_time.total_seconds()
                    except Exception:
                        pass

                thumb_bytes = self._cached_thumb
                if track_key != self._last_thumb_key:
                    self._last_thumb_key = track_key
                    thumb_bytes = None
                    if props and props.thumbnail:
                        try:
                            stream = await props.thumbnail.open_read_async()
                            size = int(stream.size)
                            if 0 < size < 10_000_000:
                                reader = DataReader(stream)
                                await reader.load_async(size)
                                buf = bytearray(size)
                                reader.read_bytes(buf)
                                thumb_bytes = bytes(buf)
                        except Exception:
                            thumb_bytes = None
                    self._cached_thumb = thumb_bytes
                    if title:
                        self._lyrics.request_lyrics(track_key, title, artist)

                with self._lock:
                    self._state = MediaState(
                        active=bool(title),
                        is_playing=is_playing,
                        title=title,
                        artist=artist,
                        app_id=app_id,
                        position=pos_sec,
                        duration=dur_sec,
                        last_sync_ts=time.monotonic(),
                        thumbnail_bytes=thumb_bytes,
                        track_key=track_key,
                    )
            except Exception:
                pass

            await asyncio.sleep(0.35)


class VolumeController:
    """Reads and modifies Windows master volume via CoreAudio (pycaw)."""

    def __init__(self):
        self._ep = None
        self._init_endpoint()

    def _init_endpoint(self):
        try:
            import comtypes
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
            comtypes.CoInitialize()
            devices = AudioUtilities.GetSpeakers()
            # Support both newer pycaw (EndpointVolume property) and classic Activate()
            if hasattr(devices, "EndpointVolume"):
                self._ep = devices.EndpointVolume
            else:
                interface = devices.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None)
                self._ep = interface.QueryInterface(IAudioEndpointVolume)
        except Exception:
            self._ep = None

    def get_volume(self) -> Tuple[float, bool]:
        if not self._ep:
            return 0.5, False
        try:
            vol = float(self._ep.GetMasterVolumeLevelScalar())
            muted = bool(self._ep.GetMute())
            return vol, muted
        except Exception:
            return 0.5, False

    def set_volume(self, level: float):
        if not self._ep:
            return
        try:
            clamped = max(0.0, min(1.0, level))
            self._ep.SetMasterVolumeLevelScalar(clamped, None)
            if clamped > 0.0:
                self._ep.SetMute(0, None)
        except Exception:
            pass

    def step_volume(self, delta: float) -> Tuple[float, bool]:
        vol, _ = self.get_volume()
        nv = max(0.0, min(1.0, vol + delta))
        self.set_volume(nv)
        return nv, False

    def toggle_mute(self) -> Tuple[float, bool]:
        if not self._ep:
            return 0.5, False
        try:
            vol, muted = self.get_volume()
            self._ep.SetMute(0 if muted else 1, None)
            return vol, not muted
        except Exception:
            return 0.5, False
