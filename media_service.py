"""
Native Windows SMTC Media Controller + Multi-source Synced LRC Lyrics + CoreAudio Volume.
- Reads exact song_id & duration from NetEase CloudMusic local playingList when available
- Falls back to LRCLIB (/api/get + /api/search) for any media player (Spotify, Chrome, Edge, QQ Music, etc.)
- Smart timeline tracking: avoids SMTC stale-position stutter & synthesizes live progress for players without SMTC timeline
- Auto-rebinds CoreAudio endpoint on headphone / speaker hot-swap
"""
import asyncio
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
from dataclasses import dataclass
from typing import List, Optional, Tuple

from netease_reader import NetEaseMemoryReader


_CREDIT_RE = re.compile(
    r"^(作词|作曲|编曲|混音|母带|制作人|歌手|演唱|录音|和声|吉他|贝斯|鼓|弦乐|监制|出品|统筹|策划|企划|文案|封面|OP|SP)\s*[:：]",
    re.IGNORECASE,
)


def friendly_app_name(app_id: str) -> str:
    low = (app_id or "").lower()
    if not low:
        return "正在播放"
    mapping = [
        ("cloudmusic", "网易云音乐"),
        ("qqmusic", "QQ 音乐"),
        ("kugou", "酷狗音乐"),
        ("kuwo", "酷我音乐"),
        ("spotify", "Spotify"),
        ("applemusic", "Apple Music"),
        ("itunes", "iTunes"),
        ("foobar", "foobar2000"),
        ("potplayer", "PotPlayer"),
        ("vlc", "VLC"),
        ("msedge", "Microsoft Edge"),
        ("chrome", "Google Chrome"),
        ("firefox", "Firefox"),
        ("bilibili", "哔哩哔哩"),
        ("music.ui", "音乐"),
    ]
    for key, label in mapping:
        if key in low:
            return label
    base = os.path.basename(app_id).replace(".exe", "").replace(".EXE", "")
    return base[:24] if base else "正在播放"


@dataclass
class MediaState:
    active: bool = False
    is_playing: bool = False
    title: str = ""
    artist: str = ""
    album: str = ""
    app_id: str = ""
    app_name: str = "正在播放"
    position: float = 0.0
    duration: float = 0.0
    last_sync_ts: float = 0.0
    can_seek: bool = False
    netease_song_id: Optional[int] = None
    thumbnail_bytes: Optional[bytes] = None
    thumbnail_sig: str = ""
    track_key: str = ""
    lyric_line: str = ""
    next_lyric_line: str = ""
    lyric_index: int = -1
    has_lyrics: bool = False
    lyric_lines: Optional[List[Tuple[float, str]]] = None

    def live_position(self) -> float:
        if not self.active:
            return 0.0
        pos = self.position
        if self.is_playing and self.last_sync_ts > 0:
            pos += (time.monotonic() - self.last_sync_ts)
        if self.duration > 0:
            pos = max(0.0, min(self.duration, pos))
        return max(0.0, pos)


@dataclass
class _TrackMeta:
    lines: List[Tuple[float, str]]
    duration: float
    song_id: Optional[int]
    fetched_at: float
    ok: bool


class LyricManager:
    """Fetches and caches synced LRC lyrics + song duration from NetEase CloudMusic & LRCLIB."""

    LRC_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:\.(\d{1,3}))?\]")
    RETRY_COOLDOWN = 18.0

    def __init__(self):
        self._lock = threading.Lock()
        self._cache: dict[str, _TrackMeta] = {}
        self._inflight: set[str] = set()

    def request_lyrics(
        self,
        track_key: str,
        title: str,
        artist: str,
        app_id: str = "",
        song_id: Optional[int] = None,
    ):
        if not title and not song_id:
            return
        now = time.monotonic()
        with self._lock:
            if track_key in self._inflight:
                return
            cached = self._cache.get(track_key)
            if cached:
                if cached.ok or (now - cached.fetched_at) < self.RETRY_COOLDOWN:
                    return
            self._inflight.add(track_key)
        threading.Thread(
            target=self._fetch_worker,
            args=(track_key, title, artist, app_id, song_id),
            daemon=True,
        ).start()

    def get_line(self, track_key: str, pos_sec: float) -> Tuple[str, str, int, bool, float, Optional[int], Optional[List[Tuple[float, str]]]]:
        with self._lock:
            meta = self._cache.get(track_key)
        if not meta:
            return "", "", -1, False, 0.0, None, None
        lines = meta.lines
        if not lines:
            return "", "", -1, False, meta.duration, meta.song_id, None

        # Crisp +0.18s visual lead matches real-time NetEase memory position & SMTC timeline right on the beat
        t = pos_sec + 0.18
        idx = -1
        for i, (ts, _txt) in enumerate(lines):
            if ts <= t:
                idx = i
            else:
                break
        if idx < 0:
            return lines[0][1], (lines[1][1] if len(lines) > 1 else ""), 0, True, meta.duration, meta.song_id, lines
        cur = lines[idx][1]
        nxt = lines[idx + 1][1] if idx + 1 < len(lines) else ""
        return cur, nxt, idx, True, meta.duration, meta.song_id, lines

    def _fetch_worker(
        self,
        track_key: str,
        title: str,
        artist: str,
        app_id: str,
        direct_song_id: Optional[int] = None,
    ):
        parsed: List[Tuple[float, str]] = []
        duration = 0.0
        song_id: Optional[int] = direct_song_id
        ok = False
        try:
            # 1. Direct NetEase song_id from live memory probe (100% exact, works in Private FM / Roam too!)
            if song_id:
                lrc_text = self._fetch_netease_lyric_by_id(song_id)
                if lrc_text:
                    parsed = self._parse_lrc(lrc_text)
                    ok = bool(parsed)

            # 2. Fallback: NetEase local playingList lookup -> song_id + duration + /api/song/lyric
            if not parsed and not song_id:
                local_id, ne_dur = self._lookup_netease_local(title, artist)
                if ne_dur > 0:
                    duration = ne_dur
                if local_id:
                    song_id = local_id
                    lrc_text = self._fetch_netease_lyric_by_id(song_id)
                    if lrc_text:
                        parsed = self._parse_lrc(lrc_text)
                        ok = bool(parsed)

            # 3. LRCLIB exact /get + fuzzy /search fallback (works globally for Spotify/Chrome/QQ/etc.)
            if not parsed:
                lrc_text, lrc_dur = self._fetch_lrclib(title, artist)
                if lrc_dur > 0 and duration <= 0:
                    duration = lrc_dur
                if lrc_text:
                    parsed = self._parse_lrc(lrc_text)
                    ok = bool(parsed)

            # Derive duration from last lyric timestamp if still unknown
            if duration <= 0 and parsed:
                duration = max(30.0, parsed[-1][0] + 15.0)
        except Exception:
            pass
        finally:
            with self._lock:
                self._cache[track_key] = _TrackMeta(
                    lines=parsed,
                    duration=duration,
                    song_id=song_id,
                    fetched_at=time.monotonic(),
                    ok=ok or duration > 0,
                )
                self._inflight.discard(track_key)

    def _lookup_netease_local(self, title: str, artist: str) -> Tuple[Optional[int], float]:
        """Read NetEase CloudMusic's local playingList JSON to get exact song_id & duration."""
        base = os.path.expandvars(r"%LOCALAPPDATA%\Netease\CloudMusic\webdata\file")
        if not os.path.isdir(base):
            return None, 0.0

        title_norm = self._norm(title)
        artist_norm = self._norm(artist)
        best_id: Optional[int] = None
        best_dur = 0.0
        best_score = -1

        for fname in ("playingList", "lastTimePlayingList", "history"):
            fpath = os.path.join(base, fname)
            if not os.path.isfile(fpath):
                continue
            try:
                with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                    data = json.load(f)
            except Exception:
                continue

            items = data.get("list") if isinstance(data, dict) else (data if isinstance(data, list) else [])
            if not isinstance(items, list):
                continue

            for item in items:
                if not isinstance(item, dict):
                    continue
                track = item.get("track") if isinstance(item.get("track"), dict) else item
                if not isinstance(track, dict):
                    continue
                t_name = str(track.get("name") or "")
                if not t_name:
                    continue
                t_norm = self._norm(t_name)
                if not t_norm:
                    continue

                score = 0
                if t_norm == title_norm:
                    score += 10
                elif title_norm in t_norm or t_norm in title_norm:
                    score += 5
                else:
                    continue

                arts = track.get("artists") or track.get("ar") or []
                art_str = " ".join(str(a.get("name") or "") for a in arts if isinstance(a, dict))
                art_norm = self._norm(art_str)
                if artist_norm and art_norm:
                    if artist_norm in art_norm or art_norm in artist_norm:
                        score += 6
                    elif any(tok in art_norm for tok in artist_norm.split() if len(tok) >= 2):
                        score += 3

                if score > best_score:
                    raw_id = track.get("id") or item.get("id")
                    try:
                        sid = int(raw_id)
                    except (TypeError, ValueError):
                        continue
                    dur_ms = track.get("duration") or track.get("dt") or 0
                    try:
                        dur_sec = float(dur_ms) / 1000.0
                    except (TypeError, ValueError):
                        dur_sec = 0.0
                    best_score = score
                    best_id = sid
                    best_dur = dur_sec
            if best_score >= 16:
                break

        return best_id, best_dur

    @staticmethod
    def _norm(s: str) -> str:
        s = (s or "").lower().strip()
        s = re.sub(r"[\s\-_/·•()（）\[\]【】'\"`]+", " ", s)
        return s.strip()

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
            return None
        try:
            return json.loads(res.stdout.decode("utf-8", errors="ignore"))
        except Exception:
            return None

    def _fetch_netease_lyric_by_id(self, song_id: int) -> str:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Referer": "https://music.163.com/",
        }
        url = f"https://music.163.com/api/song/lyric?id={song_id}&lv=1&tv=-1"
        ldata = self._http_json(url, headers)
        if not isinstance(ldata, dict):
            return ""
        lrc = ldata.get("lrc")
        if isinstance(lrc, dict):
            return str(lrc.get("lyric") or "")
        return ""

    def _fetch_lrclib(self, title: str, artist: str) -> Tuple[str, float]:
        headers = {"User-Agent": "LiquidIsland/2.0"}

        # 1) Exact match via /api/get
        params = urllib.parse.urlencode({"track_name": title, "artist_name": artist})
        data = self._http_json(f"https://lrclib.net/api/get?{params}", headers)
        if isinstance(data, dict) and data.get("syncedLyrics"):
            return str(data["syncedLyrics"]), float(data.get("duration") or 0.0)

        # 2) Search via /api/search
        query = f"{title} {artist}".strip()
        q = urllib.parse.quote(query)
        results = self._http_json(f"https://lrclib.net/api/search?q={q}", headers)
        if not isinstance(results, list) or not results:
            if artist:
                results = self._http_json(f"https://lrclib.net/api/search?q={urllib.parse.quote(title.strip())}", headers)
        if not isinstance(results, list):
            return "", 0.0

        title_norm = self._norm(title)
        artist_norm = self._norm(artist)
        best_lrc = ""
        best_dur = 0.0
        best_score = -1

        for item in results[:12]:
            if not isinstance(item, dict):
                continue
            synced = item.get("syncedLyrics") or ""
            if not synced:
                continue
            t_norm = self._norm(str(item.get("trackName") or item.get("name") or ""))
            a_norm = self._norm(str(item.get("artistName") or ""))
            score = 0
            if t_norm == title_norm:
                score += 10
            elif title_norm in t_norm or t_norm in title_norm:
                score += 5
            else:
                continue
            if artist_norm and a_norm:
                if artist_norm in a_norm or a_norm in artist_norm:
                    score += 6
                elif any(tok in a_norm for tok in artist_norm.split() if len(tok) >= 2):
                    score += 3
            if score > best_score:
                best_score = score
                best_lrc = str(synced)
                best_dur = float(item.get("duration") or 0.0)

        return best_lrc, best_dur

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
                ts = mins * 60.0 + secs + frac
                # Skip stacked credit headers near song intro (e.g. 作词/作曲/编曲/混音)
                if ts <= 6.0 and _CREDIT_RE.match(text):
                    continue
                out.append((ts, text))
        out.sort(key=lambda x: x[0])
        return out


class SMTCWorker:
    """Background asyncio thread bridging Windows SMTC to Qt UI with smart timeline sync."""

    def __init__(self):
        self._lock = threading.Lock()
        self._state = MediaState()
        self._lyrics = LyricManager()
        self._ne_reader = NetEaseMemoryReader()
        self._cmd_queue: Optional[asyncio.Queue] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop = False
        self._last_thumb_key = ""
        self._cached_thumb: Optional[bytes] = None
        self._cached_thumb_sig = ""
        self._prev_track_thumb_sig = ""
        self._thumb_pending = False
        self._thumb_retry_until = 0.0
        self._thumb_last_check = 0.0
        self._ne_cover_inflight: set[str] = set()
        self._ne_cover_cache: dict[str, bytes] = {}
        self._ne_album_cache: dict[str, str] = {}

        # Smart timeline tracking (fixes stale SMTC position stutter + supports players without SMTC timeline)
        self._tl_track_key = ""
        self._tl_pos = 0.0
        self._tl_sync_ts = 0.0
        self._tl_was_playing = False
        self._last_raw_smtc_pos = -1.0

        self._thread = threading.Thread(target=self._run_thread, daemon=True)
        self._thread.start()

    def get_state(self) -> MediaState:
        with self._lock:
            st = MediaState(
                active=self._state.active,
                is_playing=self._state.is_playing,
                title=self._state.title,
                artist=self._state.artist,
                album=self._state.album,
                app_id=self._state.app_id,
                app_name=self._state.app_name,
                position=self._state.position,
                duration=self._state.duration,
                last_sync_ts=self._state.last_sync_ts,
                can_seek=self._state.can_seek,
                netease_song_id=self._state.netease_song_id,
                thumbnail_bytes=self._state.thumbnail_bytes,
                thumbnail_sig=self._state.thumbnail_sig,
                track_key=self._state.track_key,
            )
        if st.active and st.track_key:
            cur, nxt, idx, has, fallback_dur, lrc_song_id, all_lines = self._lyrics.get_line(st.track_key, st.live_position())
            if not st.netease_song_id and lrc_song_id:
                st.netease_song_id = lrc_song_id
            if st.duration <= 0.5 and fallback_dur > 0.5:
                st.duration = fallback_dur
                cur, nxt, idx, has, _, _, all_lines = self._lyrics.get_line(st.track_key, st.live_position())
            st.lyric_line = cur
            st.next_lyric_line = nxt
            st.lyric_index = idx
            st.has_lyrics = has
            st.lyric_lines = all_lines
        return st

    def send_command(self, cmd: str, arg: float = 0.0):
        # Optimistically update local position immediately on seek so UI feels instantaneous
        if cmd == "seek":
            now = time.monotonic()
            with self._lock:
                self._tl_pos = max(0.0, float(arg))
                self._tl_sync_ts = now
                self._state.position = self._tl_pos
                self._state.last_sync_ts = now
        if self._loop and self._cmd_queue:
            self._loop.call_soon_threadsafe(self._cmd_queue.put_nowait, (cmd, arg))

    def stop(self):
        self._stop = True
        try:
            self._ne_reader.close()
        except Exception:
            pass

    def _run_thread(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._cmd_queue = asyncio.Queue()
        try:
            self._loop.run_until_complete(self._main_loop())
        except Exception:
            pass

    @staticmethod
    def _thumb_signature(data: Optional[bytes]) -> str:
        if not data:
            return ""
        n = len(data)
        return f"{n}:{data[:32].hex()}:{data[-32:].hex()}"

    def _request_netease_cover(self, track_key: str, song_id: int):
        if not song_id:
            return
        with self._lock:
            if track_key in self._ne_cover_cache or track_key in self._ne_cover_inflight:
                return
            self._ne_cover_inflight.add(track_key)
        threading.Thread(
            target=self._fetch_netease_cover_worker,
            args=(track_key, song_id),
            daemon=True,
        ).start()

    def _fetch_netease_cover_worker(self, track_key: str, song_id: int):
        img_bytes: Optional[bytes] = None
        album_name = ""
        try:
            url = f"https://music.163.com/api/song/detail/?id={song_id}&ids=%5B{song_id}%5D"
            res = subprocess.run(
                [
                    "curl.exe", "-sLg", "--max-time", "5",
                    "-H", "Referer: https://music.163.com/",
                    "-H", "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                    url,
                ],
                capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                timeout=7,
            )
            if res.returncode == 0 and res.stdout:
                data = json.loads(res.stdout.decode("utf-8", errors="ignore"))
                songs = data.get("songs") or []
                if songs and isinstance(songs[0], dict):
                    alb = songs[0].get("album") or {}
                    album_name = str(alb.get("name") or "").strip()
                    if album_name:
                        with self._lock:
                            self._ne_album_cache[track_key] = album_name
                            if len(self._ne_album_cache) > 60:
                                oldest_a = next(iter(self._ne_album_cache))
                                if oldest_a != track_key:
                                    self._ne_album_cache.pop(oldest_a, None)
                    pic_url = alb.get("picUrl") or ""
                    if pic_url:
                        sep = "&" if "?" in pic_url else "?"
                        dl_url = f"{pic_url}{sep}param=512y512"
                        img_res = subprocess.run(
                            ["curl.exe", "-sL", "--max-time", "6", dl_url],
                            capture_output=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                            timeout=8,
                        )
                        if img_res.returncode == 0 and len(img_res.stdout) > 512:
                            img_bytes = img_res.stdout
        except Exception:
            img_bytes = None
        finally:
            with self._lock:
                if album_name:
                    self._ne_album_cache[track_key] = album_name
                    if len(self._ne_album_cache) > 60:
                        oldest_a = next(iter(self._ne_album_cache))
                        if oldest_a != track_key:
                            self._ne_album_cache.pop(oldest_a, None)
                if img_bytes:
                    self._ne_cover_cache[track_key] = img_bytes
                    # Keep cache bounded (12 HD covers max to keep RAM tight)
                    if len(self._ne_cover_cache) > 12:
                        oldest = next(iter(self._ne_cover_cache))
                        if oldest != track_key:
                            self._ne_cover_cache.pop(oldest, None)
                self._ne_cover_inflight.discard(track_key)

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
                            pb_chk = session.get_playback_info()
                            can_s = bool(pb_chk and pb_chk.controls and pb_chk.controls.is_playback_position_enabled)
                            if can_s:
                                # WinRT expects 100-nanosecond ticks
                                await session.try_change_playback_position_async(int(max(0.0, arg) * 10_000_000))
                    except Exception:
                        pass

            if not session:
                with self._lock:
                    self._state = MediaState(active=False)
                await asyncio.sleep(0.45)
                continue

            try:
                now = time.monotonic()
                pb = session.get_playback_info()
                is_playing = pb.playback_status == PlaybackStatus.PLAYING
                can_seek = bool(pb and pb.controls and pb.controls.is_playback_position_enabled)
                props = await session.try_get_media_properties_async()
                title = (props.title or "").strip() if props else ""
                artist = (props.artist or "").strip() if props else ""
                album = (props.album_title or "").strip() if props else ""
                app_id = session.source_app_user_model_id or ""
                track_key = f"{title}||{artist}"

                tl = session.get_timeline_properties()
                raw_pos = 0.0
                raw_dur = 0.0
                if tl:
                    try:
                        raw_pos = max(0.0, tl.position.total_seconds())
                        raw_dur = max(0.0, tl.end_time.total_seconds())
                    except Exception:
                        pass

                # Live read-only memory probe for NetEase CloudMusic (exact position, duration & song_id!)
                ne_live = None
                if "cloudmusic" in app_id.lower():
                    try:
                        ne_live = self._ne_reader.read()
                    except Exception:
                        ne_live = None

                ne_song_id: Optional[int] = None
                if ne_live is not None:
                    raw_pos = ne_live.position
                    if ne_live.duration > 0.5:
                        raw_dur = ne_live.duration
                    ne_song_id = ne_live.song_id
                    # Key by song_id when available so track switches & repeat-one are instant
                    if ne_song_id:
                        track_key = f"ne:{ne_song_id}||{title}"

                has_live_tl = (ne_live is not None and raw_dur > 0.5)
                has_smtc_tl = (ne_live is None and raw_dur > 0.5)

                # Update smart timeline state under lock
                with self._lock:
                    if has_live_tl:
                        # Direct real-time timeline from NetEase memory probe (sub-second accurate!)
                        self._tl_track_key = track_key
                        self._tl_pos = raw_pos
                        self._tl_sync_ts = now
                        self._tl_was_playing = is_playing
                        self._last_raw_smtc_pos = raw_pos
                    elif track_key != self._tl_track_key:
                        self._tl_track_key = track_key
                        self._tl_pos = raw_pos if has_smtc_tl else (0.55 if is_playing else 0.0)
                        self._tl_sync_ts = now
                        self._tl_was_playing = is_playing
                        self._last_raw_smtc_pos = raw_pos
                    else:
                        if self._tl_was_playing and self._tl_sync_ts > 0:
                            self._tl_pos += (now - self._tl_sync_ts)
                        self._tl_sync_ts = now
                        self._tl_was_playing = is_playing

                        if has_smtc_tl and abs(raw_pos - self._last_raw_smtc_pos) > 0.05:
                            self._last_raw_smtc_pos = raw_pos
                            if abs(raw_pos - self._tl_pos) > 0.65:
                                self._tl_pos = raw_pos

                    if raw_dur > 0.5:
                        self._tl_pos = max(0.0, min(raw_dur, self._tl_pos))
                    cur_pos = self._tl_pos
                    cur_sync_ts = self._tl_sync_ts

                # Smart cover refresh: prevents stale previous-song cover when SMTC updates thumbnail late!
                if track_key != self._last_thumb_key:
                    self._prev_track_thumb_sig = self._cached_thumb_sig
                    self._last_thumb_key = track_key
                    self._cached_thumb = None
                    self._cached_thumb_sig = ""
                    self._thumb_pending = True
                    self._thumb_retry_until = now + 5.0
                    self._thumb_last_check = 0.0
                    if ne_song_id:
                        self._request_netease_cover(track_key, ne_song_id)

                # Prefer exact NetEase cover & album name fetched by song_id once available
                with self._lock:
                    ne_cov = self._ne_cover_cache.get(track_key)
                    ne_alb = self._ne_album_cache.get(track_key, "")
                if not album and ne_alb:
                    album = ne_alb
                if ne_cov:
                    ne_sig = self._thumb_signature(ne_cov)
                    if ne_sig != self._cached_thumb_sig:
                        self._cached_thumb = ne_cov
                        self._cached_thumb_sig = ne_sig
                    self._thumb_pending = False
                elif self._thumb_pending and (now - self._thumb_last_check) >= 0.30:
                    self._thumb_last_check = now
                    new_bytes = None
                    if props and props.thumbnail:
                        try:
                            stream = await props.thumbnail.open_read_async()
                            size = int(stream.size)
                            if 0 < size < 10_000_000:
                                reader = DataReader(stream)
                                await reader.load_async(size)
                                buf = bytearray(size)
                                reader.read_bytes(buf)
                                new_bytes = bytes(buf)
                        except Exception:
                            new_bytes = None
                    new_sig = self._thumb_signature(new_bytes)
                    if new_bytes and new_sig != self._prev_track_thumb_sig:
                        # Fresh cover confirmed different from previous track!
                        self._cached_thumb = new_bytes
                        self._cached_thumb_sig = new_sig
                        self._thumb_pending = False
                    elif now >= self._thumb_retry_until:
                        # Timeout (e.g. two songs from the same album share identical cover) -> accept it
                        if new_bytes:
                            self._cached_thumb = new_bytes
                            self._cached_thumb_sig = new_sig
                        self._thumb_pending = False

                thumb_bytes = self._cached_thumb
                thumb_sig = self._cached_thumb_sig

                if title or ne_song_id:
                    self._lyrics.request_lyrics(track_key, title, artist, app_id, song_id=ne_song_id)

                with self._lock:
                    self._state = MediaState(
                        active=bool(title),
                        is_playing=is_playing,
                        title=title,
                        artist=artist,
                        album=album,
                        app_id=app_id,
                        app_name=friendly_app_name(app_id),
                        position=cur_pos,
                        duration=raw_dur,
                        last_sync_ts=cur_sync_ts,
                        can_seek=can_seek,
                        netease_song_id=ne_song_id,
                        thumbnail_bytes=thumb_bytes,
                        thumbnail_sig=thumb_sig,
                        track_key=track_key,
                    )
            except Exception:
                pass

            await asyncio.sleep(0.15)


class VolumeController:
    """Reads and modifies Windows master volume via CoreAudio (pycaw) with hot-swap recovery."""

    def __init__(self):
        self._ep = None
        self._last_bind_ts = 0.0
        self._com_inited = False
        self._init_endpoint()

    def _init_endpoint(self):
        try:
            import comtypes
            from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

            if not self._com_inited:
                try:
                    comtypes.CoInitialize()
                except Exception:
                    pass
                self._com_inited = True

            devices = AudioUtilities.GetSpeakers()
            if hasattr(devices, "EndpointVolume"):
                self._ep = devices.EndpointVolume
            else:
                interface = devices.Activate(IAudioEndpointVolume._iid_, comtypes.CLSCTX_ALL, None)
                self._ep = interface.QueryInterface(IAudioEndpointVolume)
            self._last_bind_ts = time.monotonic()
        except Exception:
            self._ep = None

    def _ensure_endpoint(self):
        # Periodically refresh binding (every 6s) so Bluetooth / headphone hot-swap works seamlessly
        if not self._ep or (time.monotonic() - self._last_bind_ts) > 6.0:
            self._init_endpoint()

    def get_volume(self) -> Tuple[float, bool]:
        self._ensure_endpoint()
        if not self._ep:
            return 0.5, False
        try:
            vol = float(self._ep.GetMasterVolumeLevelScalar())
            muted = bool(self._ep.GetMute())
            return vol, muted
        except Exception:
            self._init_endpoint()
            if not self._ep:
                return 0.5, False
            try:
                return float(self._ep.GetMasterVolumeLevelScalar()), bool(self._ep.GetMute())
            except Exception:
                return 0.5, False

    def set_volume(self, level: float):
        self._ensure_endpoint()
        if not self._ep:
            return
        try:
            clamped = max(0.0, min(1.0, level))
            self._ep.SetMasterVolumeLevelScalar(clamped, None)
            if clamped > 0.0:
                self._ep.SetMute(0, None)
        except Exception:
            self._init_endpoint()

    def step_volume(self, delta: float) -> Tuple[float, bool]:
        vol, _ = self.get_volume()
        nv = max(0.0, min(1.0, vol + delta))
        self.set_volume(nv)
        return nv, False

    def toggle_mute(self) -> Tuple[float, bool]:
        self._ensure_endpoint()
        if not self._ep:
            return 0.5, False
        try:
            vol, muted = self.get_volume()
            self._ep.SetMute(0 if muted else 1, None)
            return vol, not muted
        except Exception:
            self._init_endpoint()
            return 0.5, False
