"""YouTube search/download. Run: uv run python -m ktvibes.youtube QUERY"""
import hashlib
import importlib.metadata
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

log = logging.getLogger(__name__)
ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
YTDLP_CHECK_INTERVAL = 24 * 3600
VERSION_RE = re.compile(r"^(\d+(?:\.\d+)+)(?:\.post(\d+))?$")
_cache_dir: Path | None = Path(os.environ["KTVIBES_CACHE"]) if os.environ.get("KTVIBES_CACHE") else None
_import_lock = threading.Lock()

SEARCH_TTL = 600
SEARCH_CACHE_MAX = 64
_search_lock = threading.Lock()
_search_cache: dict[tuple[str, int, int], tuple[float, list[dict]]] = {}

INFO_TTL = 1800
INFO_CACHE_MAX = 16
_info_lock = threading.Lock()
_recent_info: dict[str, tuple[float, dict]] = {}
_rate_lock = threading.Lock()
_rate_limited_until = 0.0

def configure_cache(cache: Path) -> None:
    """Point the yt-dlp sidecar updater/loader at KTVibes' cache directory."""
    global _cache_dir
    _cache_dir = cache

def _parse_version(version: str) -> tuple[tuple[int, ...], int] | None:
    m = VERSION_RE.fullmatch((version or "").strip())
    if not m:
        return None
    return tuple(int(part) for part in m[1].split(".")), int(m[2] or 0)

def auto_update_enabled() -> bool:
    raw = os.environ.get("KTVIBES_AUTO_UPDATE_YTDLP", "").strip().lower()
    if raw:
        return raw not in ("0", "false", "off", "no")
    return "PYTEST_CURRENT_TEST" not in os.environ and "unittest" not in sys.modules

def _bundled_version(package: str = "yt-dlp", cache: Path | None = None) -> tuple[tuple[int, ...], int] | None:
    effective_cache = cache if cache is not None else _cache_dir
    sidecar_root = (effective_cache / "yt-dlp").resolve() if effective_cache is not None else None
    paths = []
    for entry in sys.path:
        if sidecar_root is not None:
            try:
                if Path(entry or ".").resolve().is_relative_to(sidecar_root):
                    continue
            except OSError:
                pass
        paths.append(entry)
    wanted = package.lower().replace("_", "-")
    for dist in importlib.metadata.distributions(path=paths):
        name = (dist.metadata.get("Name") or "").lower().replace("_", "-")
        if name == wanted:
            return _parse_version(dist.version)
    return None

def _active_sidecar_dir(cache: Path) -> Path | None:
    root = cache / "yt-dlp"
    try:
        state = json.loads((root / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(state, dict):
        return None
    dirname = state.get("dir")
    if not isinstance(dirname, str) or not dirname or dirname == "." or "/" in dirname or "\\" in dirname or ".." in dirname:
        return None
    version = _parse_version(str(state.get("version") or ""))
    if version is None:
        return None
    bundled = _bundled_version("yt-dlp", cache)
    if bundled is not None and version <= bundled:
        return None
    pkg_dir = root / dirname
    if not (pkg_dir / "yt_dlp" / "__init__.py").is_file():
        return None
    return pkg_dir

def _pick_wheel(data: dict) -> tuple[str, str] | None:
    for entry in data.get("urls") or ():
        if not isinstance(entry, dict):
            continue
        filename = entry.get("filename") or ""
        url = entry.get("url") or ""
        sha256 = (entry.get("digests") or {}).get("sha256") or ""
        if (
            entry.get("packagetype") == "bdist_wheel"
            and filename.endswith("-py3-none-any.whl")
            and not entry.get("yanked")
            and isinstance(url, str) and url
            and isinstance(sha256, str) and re.fullmatch(r"[0-9a-fA-F]{64}", sha256)
        ):
            return url, sha256.lower()
    return None

def _extract_wheel(raw: bytes, expected_sha256: str, destination: Path) -> None:
    actual = hashlib.sha256(raw).hexdigest().lower()
    if actual != expected_sha256.lower():
        raise ValueError(f"SHA-256 mismatch for wheel: expected {expected_sha256}, got {actual}")
    destination.mkdir(parents=True, exist_ok=True)
    dest_root = destination.resolve()
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for member in archive.infolist():
            target = (dest_root / member.filename).resolve()
            if not target.is_relative_to(dest_root):
                raise ValueError(f"Unsafe wheel path: {member.filename}")
        archive.extractall(dest_root)

def _fetch_bytes(url: str, timeout: int) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "KTVibes"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()

def _prune_old_sidecars(root: Path, keep: Path | None = None) -> None:
    active_paths = set()
    for entry in sys.path:
        if entry:
            try:
                active_paths.add(Path(entry).resolve())
            except OSError:
                pass
    keep_resolved = keep.resolve() if keep is not None else None
    for child in root.glob("pkg-*"):
        if not child.is_dir():
            continue
        try:
            resolved = child.resolve()
        except OSError:
            continue
        if resolved == keep_resolved or resolved in active_paths:
            continue
        shutil.rmtree(child, ignore_errors=True)

def auto_update(cache: Path, *, force: bool = False) -> bool:
    """Check PyPI at most once a day for a newer stable yt-dlp (+ yt-dlp-ejs) wheel in cache/yt-dlp."""
    configure_cache(cache)
    if not force and not auto_update_enabled():
        return False
    root = cache / "yt-dlp"
    state_path = root / "state.json"
    try:
        loaded = json.loads(state_path.read_text(encoding="utf-8"))
        state = loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        state = {}
    bundled_ver = _bundled_version("yt-dlp", cache)
    active_dir = _active_sidecar_dir(cache)
    if active_dir is None and root.is_dir():
        _prune_old_sidecars(root)
    if not force and time.time() - float(state.get("checked") or 0) < YTDLP_CHECK_INTERVAL:
        return False
    def save_state(payload: dict) -> None:
        root.mkdir(parents=True, exist_ok=True)
        tmp = root / "state.tmp"
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(state_path)
    data = json.loads(_fetch_bytes("https://pypi.org/pypi/yt-dlp/json", timeout=10).decode("utf-8"))
    info = data.get("info") or {}
    latest_str = str(info.get("version") or "")
    latest_ver = _parse_version(latest_str)
    sidecar_ver = _parse_version(str(state.get("version") or "")) if active_dir else None
    current_ver = max((v for v in (bundled_ver, sidecar_ver) if v is not None), default=None)
    if not latest_ver or (current_ver is not None and latest_ver <= current_ver):
        save_state({"checked": time.time(), **({"version": state["version"], "dir": active_dir.name} if active_dir else {})})
        return False
    yt_wheel = _pick_wheel(data)
    if yt_wheel is None:
        return False
    ejs_wheel = None
    for req in info.get("requires_dist") or ():
        if isinstance(req, str) and (match := re.match(r"^yt-dlp-ejs==([0-9][0-9.]*)\b", req.strip(), re.I)):
            ejs_data = json.loads(_fetch_bytes(f"https://pypi.org/pypi/yt-dlp-ejs/{match[1]}/json", timeout=10).decode("utf-8"))
            ejs_wheel = _pick_wheel(ejs_data)
            if ejs_wheel is None:
                return False
            break
    staging = root / f"pkg-{latest_str}.tmp"
    target = root / f"pkg-{latest_str}"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    try:
        _extract_wheel(_fetch_bytes(yt_wheel[0], timeout=30), yt_wheel[1], staging)
        if ejs_wheel is not None:
            _extract_wheel(_fetch_bytes(ejs_wheel[0], timeout=30), ejs_wheel[1], staging)
        if not (staging / "yt_dlp" / "__init__.py").is_file():
            raise ValueError("Downloaded yt-dlp wheel missing yt_dlp/__init__.py")
        if target.exists():
            shutil.rmtree(target)
        staging.replace(target)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    save_state({"checked": time.time(), "version": latest_str, "dir": target.name})
    _prune_old_sidecars(root, keep=target)
    log.info("Updated yt-dlp sidecar to %s", latest_str)
    return True

def _yt_dlp():
    with _import_lock:
        if "yt_dlp" in sys.modules:
            return sys.modules["yt_dlp"]
        if auto_update_enabled() and _cache_dir is not None and (pkg := _active_sidecar_dir(_cache_dir)):
            pkg_str = str(pkg)
            inserted = False
            try:
                if pkg_str not in sys.path:
                    sys.path.insert(0, pkg_str)
                    inserted = True
                import yt_dlp
                return yt_dlp
            except Exception:
                log.warning("Could not load yt-dlp sidecar from %s; falling back to bundled copy", pkg, exc_info=True)
                if inserted and pkg_str in sys.path:
                    sys.path.remove(pkg_str)
                for name in list(sys.modules):
                    if name == "yt_dlp" or name.startswith(("yt_dlp.", "yt_dlp_ejs")):
                        del sys.modules[name]
                try:
                    (_cache_dir / "yt-dlp" / "state.json").unlink(missing_ok=True)
                except OSError:
                    pass
        import yt_dlp
        return yt_dlp

def suggest(query: str) -> list[str]:
    """YouTube's own search-box completions for a partial query."""
    url = "https://suggestqueries.google.com/complete/search?" + urllib.parse.urlencode({"client": "firefox", "ds": "yt", "q": query})
    with urllib.request.urlopen(url, timeout=3) as response:
        return [s for s in json.loads(response.read().decode("utf-8", "replace"))[1] if isinstance(s, str) and not NOT_MUSIC.search(s)][:8]

def parse_title(title: str, channel: str = "") -> dict:
    clean = re.sub(r"\s*[\[(（【][^\])）】]*(?:official|music video|lyrics?|mv|audio|4k|hd|hq|remaster(?:ed)?|官方|歌詞|歌词|뮤직비디오)[^\])）】]*[\])）】]", "", title, flags=re.I).strip()
    clean = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]", "", clean).strip()  # emoji: "(Lyrics) 🎵"
    clean = re.sub(r"\s*(?:[-–—|｜]|//)?\s*(?:official\s+)?(?:music\s+video|mv|lyric video|lyrics?)\s*$", "", clean, flags=re.I).strip()
    bracketed = re.match(r"(.+?)\s*【([^】]+)】", clean)
    if bracketed:  # "周杰倫 Jay Chou【晴天 Sunny Day】", even with a trailing "華視偶像劇…片尾曲"
        return {"artist": bracketed[1], "title": bracketed[2]}
    parts = re.split(r"\s+[-–—｜|]\s+", clean, maxsplit=1)
    channel = re.sub(r"\s*- Topic$", "", channel)
    if len(parts) == 2 and channel and same_name(parts[1], channel) and not same_name(parts[0], channel):
        parts.reverse()  # "Numb [4K Upgrade] - Linkin Park" on the Linkin Park channel: title first
    return {"artist": parts[0] if len(parts) == 2 else channel, "title": parts[-1]}

def same_name(a: str, b: str) -> bool:
    """Loose name match, ignoring case, spaces, punctuation and a "VEVO"/"Official" suffix."""
    key = lambda s: re.sub(r"(?:vevo|official)$", "", re.sub(r"\W", "", s.casefold()))
    return bool(key(a)) and key(a) == key(b)

# Searches are for songs to sing: these are rarely the song itself, or lack the vocals that separation needs.
NOT_MUSIC = re.compile(r"\b(?:reactions?|react(?:s|ing)?|dance practice|dance break|choreography|tutorial|lesson|how to|"
                       r"compilation|playlist|mix|nonstop|full album|karaoke|instrumental|inst\.|8d audio|sped up|slowed|"
                       r"behind the scenes|interview|vlog|teaser|trailer|shorts?)\b|#shorts", re.I)

def is_music(title: str, duration) -> bool:
    """A plausible single song: 1-10 minutes, and not a reaction, lesson, mix or similar."""
    return not NOT_MUSIC.search(title or "") and (duration is None or 60 <= duration <= 600)

def search(query: str, page: int = 0, size: int = 10) -> list[dict]:
    """One page of results; YouTube search has no offset, so later pages fetch the earlier ones too."""
    key = (" ".join(query.split()).casefold(), page, size)
    now = time.monotonic()
    with _search_lock:
        cached = _search_cache.get(key)
        if cached and now - cached[0] <= SEARCH_TTL:
            return [{**e, "parsed": dict(e["parsed"])} for e in cached[1]]
        if cached:
            _search_cache.pop(key, None)
    yt_dlp = _yt_dlp()
    first, last = page * size + 1, (page + 1) * size
    with yt_dlp.YoutubeDL({**base_options(), "extract_flat": True, "quiet": True, "noprogress": True, "skip_download": True,
                           "socket_timeout": 20, "playlist_items": f"{first}-{last}"}) as ydl:
        result = ydl.extract_info(f"ytsearch{last}:{query}", download=False)
    entries = [{"id": e["id"], "title": e.get("title", "Untitled"), "channel": e.get("channel") or e.get("uploader", ""),
                "duration": e.get("duration"), "thumbnail": f'https://i.ytimg.com/vi/{e["id"]}/mqdefault.jpg',
                "parsed": parse_title(e.get("title", ""), e.get("channel") or e.get("uploader", ""))}
               for e in result.get("entries", []) if e and ID.fullmatch(e.get("id", "")) and is_music(e.get("title", ""), e.get("duration"))]
    with _search_lock:
        now = time.monotonic()
        for old_key, (stamp, _) in list(_search_cache.items()):
            if now - stamp > SEARCH_TTL:
                _search_cache.pop(old_key, None)
        while len(_search_cache) >= SEARCH_CACHE_MAX and key not in _search_cache:
            oldest = min(_search_cache, key=lambda k: _search_cache[k][0])
            _search_cache.pop(oldest, None)
        _search_cache[key] = (now, [{**e, "parsed": dict(e["parsed"])} for e in entries])
    return entries

def _remember_info(video_id: str, info: dict, yt_dlp_mod) -> None:
    if not isinstance(info, dict) or not info.get("formats"):
        return
    clean = yt_dlp_mod.YoutubeDL.sanitize_info(info, remove_private_keys=True)
    with _info_lock:
        now = time.monotonic()
        for old_id, (stamp, _) in list(_recent_info.items()):
            if now - stamp > INFO_TTL:
                _recent_info.pop(old_id, None)
        while len(_recent_info) >= INFO_CACHE_MAX and video_id not in _recent_info:
            oldest = min(_recent_info, key=lambda k: _recent_info[k][0])
            _recent_info.pop(oldest, None)
        _recent_info[video_id] = (now, clean)

def _take_info(video_id: str) -> dict | None:
    with _info_lock:
        entry = _recent_info.pop(video_id, None)
    if entry is None:
        return None
    stamp, clean = entry
    return clean if time.monotonic() - stamp <= INFO_TTL else None

def has_cached_info(video_id: str) -> bool:
    with _info_lock:
        entry = _recent_info.get(video_id)
        if entry is None:
            return False
        if time.monotonic() - entry[0] > INFO_TTL:
            _recent_info.pop(video_id, None)
            return False
        return True

def note_rate_limit(cooldown: float = 15.0) -> None:
    global _rate_limited_until
    with _rate_lock:
        _rate_limited_until = max(_rate_limited_until, time.monotonic() + cooldown)

def rate_limited_until() -> float:
    with _rate_lock:
        return _rate_limited_until

def _with_progress(options: dict, progress) -> dict:
    if not progress:
        return options
    def hook(d):
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if d.get("status") == "downloading" and total:
            progress(min(1.0, d.get("downloaded_bytes", 0) / total))
    return {**options, "progress_hooks": [hook]}

def _extract(options: dict, video_id: str, progress=None, attempts: int = 4) -> dict:
    """Download with fresh stream URLs on HTTP 403, which YouTube returns intermittently.

    progress(fraction) is called from yt-dlp's download thread.
    """
    yt_dlp = _yt_dlp()
    options = _with_progress({"sleep_interval_requests": 0.5, **options}, progress)
    for attempt in range(attempts):
        try:
            with yt_dlp.YoutubeDL(options) as ydl:
                return ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=True)
        except yt_dlp.utils.DownloadError as error:
            if is_rate_limited(error):
                note_rate_limit()
                raise
            if "403" not in str(error) or attempt == attempts - 1:
                raise
            time.sleep(3 * (attempt + 1))

def download(video_id: str, directory: Path, progress=None) -> dict:
    if not ID.fullmatch(video_id):
        raise ValueError("Invalid YouTube ID")
    directory.mkdir(parents=True, exist_ok=True)
    info = _extract({**base_options(), "format": "bestaudio[ext=m4a]/bestaudio", "outtmpl": str(directory / "audio.%(ext)s"),
                     "noplaylist": True, "quiet": True, "noprogress": True, "socket_timeout": 30,
                     "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "m4a"}]}, video_id, progress)
    _remember_info(video_id, info, _yt_dlp())
    return {"duration": info.get("duration"), "source_title": info.get("title", "")}

VIDEO_HEIGHT = int(os.environ.get("KTVIBES_VIDEO_HEIGHT", 720))
BOT_CHECK = re.compile(r"confirm you.re not a bot", re.I)
RATE_LIMIT = re.compile(r"HTTP Error 429|Too Many Requests", re.I)
BOT_HELP = ("YouTube wants this computer to prove it isn't a bot (it happens after many downloads). "
            "Wait a while and Retry, or let KTVibes use a secondary account's YouTube login: "
            "see KTVIBES_COOKIES_FROM_BROWSER or KTVIBES_COOKIES_FILE in the README.")
RATE_HELP = "YouTube is temporarily rate-limiting downloads from this network (HTTP 429). Wait a few minutes and Retry."

def is_rate_limited(error: Exception) -> bool:
    return bool(BOT_CHECK.search(str(error)) or RATE_LIMIT.search(str(error)))

def explain(error: Exception) -> str:
    """A yt-dlp error in words a host can act on."""
    text = str(error)
    if BOT_CHECK.search(text):
        return BOT_HELP
    if RATE_LIMIT.search(text):
        return RATE_HELP
    return text[-500:]

def base_options() -> dict:
    """yt-dlp options for every request: Node.js for YouTube's player code, and optionally a cookies.txt
    file (KTVIBES_COOKIES_FILE) or a browser's YouTube cookies (KTVIBES_COOKIES_FROM_BROWSER=firefox)."""
    cookiefile = os.environ.get("KTVIBES_COOKIES_FILE", "").strip()
    browser = os.environ.get("KTVIBES_COOKIES_FROM_BROWSER", "").strip()
    opts: dict = {"js_runtimes": {"node": {}}}
    if cookiefile:
        opts["cookiefile"] = cookiefile
    elif browser:
        opts["cookiesfrombrowser"] = (browser,)
    return opts

def download_video(video_id: str, directory: Path, progress=None) -> None:
    """Cache browser-compatible H.264 video with no embedded audio; 720p is about half the size of 1080p."""
    if not ID.fullmatch(video_id):
        raise ValueError("Invalid YouTube ID")
    directory.mkdir(parents=True, exist_ok=True)
    source = directory / "video-source.mp4"
    temporary = directory / "video.tmp.mp4"
    video_options = {
        **base_options(),
        "format": f"bestvideo[ext=mp4][vcodec^=avc1][height<={VIDEO_HEIGHT}]/best[ext=mp4][vcodec^=avc1][height<={min(VIDEO_HEIGHT, 720)}]",
        "outtmpl": str(source), "noplaylist": True, "quiet": True, "noprogress": True, "socket_timeout": 30,
    }
    yt_dlp = _yt_dlp()
    cached_info = _take_info(video_id)
    try:
        if cached_info is not None:
            try:
                with yt_dlp.YoutubeDL(_with_progress(video_options, progress)) as ydl:
                    ydl.process_ie_result(cached_info, download=True)
            except yt_dlp.utils.YoutubeDLError as error:
                if is_rate_limited(error):
                    note_rate_limit()
                    raise
                if "Requested format is not available" in str(error):
                    raise
                source.unlink(missing_ok=True)
                time.sleep(3)
                _extract(video_options, video_id, progress, attempts=3)
        else:
            _extract(video_options, video_id, progress)
        subprocess.run(["ffmpeg", "-nostdin", "-y", "-i", str(source), "-map", "0:v:0", "-an",
                        "-c:v", "copy", "-movflags", "+faststart", str(temporary)],
                       check=True, capture_output=True)
        temporary.replace(directory / "video.mp4")
    finally:
        source.unlink(missing_ok=True)
        temporary.unlink(missing_ok=True)

if __name__ == "__main__":
    print(json.dumps(search(" ".join(sys.argv[1:]) or "bohemian rhapsody"), ensure_ascii=False, indent=2))
