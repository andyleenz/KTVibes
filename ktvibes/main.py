import asyncio
from contextlib import asynccontextmanager, suppress
import io
import json
import os
import shutil
from pathlib import Path
import socket
import math
from typing import Literal
import qrcode
import qrcode.image.svg
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from .queue import State
from . import lyrics, songbook, stems, worker, youtube

ROOT = Path(__file__).resolve().parent.parent
CACHE = Path(os.environ.get("KTVIBES_CACHE", ROOT / "cache"))
PORT = int(os.environ.get("KTVIBES_PORT", 8765))
state = State()

@asynccontextmanager
async def lifespan(app):
    CACHE.mkdir(parents=True, exist_ok=True)
    state.build = build()
    await asyncio.to_thread(songbook.backfill, CACHE, stems.prepared)  # caches from before the songbook
    state.restore(CACHE / "queue.json", seed=lambda: {id: meta["prepared"] for id, meta in prepared_songs().items()})
    task = asyncio.create_task(worker.run(state, CACHE))
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

def build() -> str:
    """Fingerprint of the files the pages load. A TV left open across an update reloads itself
    instead of running old code against the new server."""
    import hashlib
    digest = hashlib.sha256()
    for path in sorted((ROOT / "static").rglob("*")):
        if path.is_file():
            digest.update(path.name.encode() + path.read_bytes())
    return digest.hexdigest()[:12]

app = FastAPI(title="KTVibes", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

@app.middleware("http")
async def revalidate_static(request, call_next):
    # Pages load plain JS/CSS without a build step; revalidate so edits show up on reload.
    # Media too: a song's tracks keep their URL when converted to a new format or prepared again.
    response = await call_next(request)
    if request.url.path.startswith(("/static/", "/media/")) or request.url.path in ("/", "/tv", "/remote"):
        response.headers["Cache-Control"] = "no-cache"
    return response

# The TV is the front page: someone on a laptop can open the remote from it, but not the other way round.
@app.get("/")
@app.get("/tv")
async def tv():
    return FileResponse(ROOT / "static/tv.html")

@app.get("/remote")
async def remote():
    return FileResponse(ROOT / "static/remote.html")

@app.get("/api/state")
async def get_state():
    return state.snapshot()

@app.get("/api/current/lyrics")
async def current_lyrics():
    """The playing song's timed lyrics, for a remote (its broadcasts leave them out; only the TV gets them)."""
    song = state.current
    return {"key": song and song["key"], "lyrics_rev": song.get("lyrics_rev", 0) if song else 0,
            "offset": state.offset, "lines": song and song.get("lyrics")}

@app.get("/api/suggest")
async def suggest(q: str = Query(min_length=1, max_length=200)):
    try:
        return await asyncio.to_thread(youtube.suggest, q)
    except Exception:
        return []  # completions are a nicety; never surface their failures

@app.get("/api/search")
async def search(q: str = Query(min_length=1, max_length=200), page: int = Query(0, ge=0, le=9)):
    try:
        results = await asyncio.to_thread(youtube.search, q, page)
    except Exception as exc:
        raise HTTPException(502, f"YouTube search failed: {youtube.explain(exc)}") from exc
    # Prepared songs start right away; the remote marks them.
    cached = prepared_songs()
    return [{**result, "cached": result["id"] in cached} for result in results]

class Song(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{11}$")
    artist: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=300)

    @field_validator("artist", "title")
    @classmethod
    def nonempty(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("Artist and title must not be blank")
        return value

def prepared_songs() -> dict:
    """Cached songs with stems and confirmed details, by video id."""
    songs = {}
    for meta_path in CACHE.glob("*/meta.json"):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            prepared = meta_path.stat().st_mtime
        except (OSError, ValueError):
            continue
        video_id = meta_path.parent.name
        if youtube.ID.fullmatch(video_id) and meta.get("artist") and meta.get("title") and stems.prepared(meta_path.parent):
            songs[video_id] = {"id": video_id, "artist": meta["artist"], "title": meta["title"], "duration": meta.get("duration"),
                               "thumbnail": f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg", "prepared": prepared, "number": meta.get("number")}
    return songs

@app.get("/api/recent")
async def recent(limit: int = Query(20, ge=1, le=50)):
    """Songs that went on stage, most recent first, so the remote can re-queue them without a search."""
    songs = prepared_songs()
    played = sorted((when, video_id) for video_id, when in state.played.items() if video_id in songs)
    return [{k: v for k, v in songs[video_id].items() if k != "prepared"} for _, video_id in reversed(played[-limit:])]

@app.get("/api/songbook")
async def songbook_list():
    """Prepared songs by songbook number, for the remote's keypad and library (with when each was prepared, for 신곡,
    and last sung, for Recent)."""
    return sorted(({**s, "played": state.played.get(s["id"])} for s in prepared_songs().values() if s.get("number")),
                  key=lambda s: s["number"])

@app.get("/api/ambient")
async def ambient():
    """Cached music videos the TV loops, muted, behind an empty stage: only songs that were prepared,
    so a video left behind by a failed download never shows up between songs."""
    return sorted(path.parent.name for path in CACHE.glob("*/video.mp4") if youtube.ID.fullmatch(path.parent.name) and stems.prepared(path.parent))

def song_meta(video_id: str) -> tuple[Path, dict]:
    folder = CACHE / video_id
    if not youtube.ID.fullmatch(video_id) or not (folder / "meta.json").is_file():
        raise HTTPException(404, "Song not found")
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    if not meta.get("artist") or not meta.get("title") or not meta.get("duration"):
        raise HTTPException(409, "This song isn't fully prepared yet")
    return folder, meta

def lrclib_failed(exc: Exception) -> HTTPException:
    """LRCLIB's rate limit (429) and busy (503) answers pass through with how long to wait, so the remote
    can hold off instead of being refused again; anything else is a plain lookup failure."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status not in (429, 503):
        return HTTPException(502, f"Lyrics lookup failed: {exc}")
    try:
        wait = max(1, min(60, math.ceil(float(response.headers.get("Retry-After")))))
    except (TypeError, ValueError, OverflowError):  # missing, or an HTTP date
        wait = 5 if status == 429 else 1
    reason = "LRCLIB is limiting lyric lookups" if status == 429 else "LRCLIB is busy"
    return HTTPException(status, f"{reason}. Please wait {wait} second{'s' if wait > 1 else ''}, then try again.",
                         headers={"Retry-After": str(wait)})

@app.get("/api/songs/{video_id}/lyrics")
async def lyric_options(video_id: str, q: str = Query("", max_length=200)):
    """Every LRCLIB version that fits the song, best first, so the remote can pick a language or edition.
    With `q`, a free-text search instead, for songs the automatic lookup missed or got wrong."""
    folder, meta = song_meta(video_id)
    current = (folder / "lyrics.lrc").read_text(encoding="utf-8") if (folder / "lyrics.lrc").is_file() else ""
    try:
        found = await (lyrics.search(q.strip(), meta["duration"]) if q.strip() else
                       lyrics.candidates(meta["artist"], meta["title"], meta["duration"], (meta.get("source_title") or "",), exhaustive=True))
    except Exception as exc:
        raise lrclib_failed(exc) from exc
    options = []
    for c in found:
        raw = c.get("syncedLyrics") or ""
        lines = [line["text"] for line in lyrics.parse_lrc(raw) if line.get("text")]
        options.append({"id": c.get("id"), "track": c.get("trackName"), "artist": c.get("artistName"), "album": c.get("albumName"),
                        "language": lyrics.LANGUAGES[lyrics.script(raw)], "lines": len(lines), "preview": lines[:2], "current": raw == current,
                        # seconds longer (+) or shorter than this song: a big gap usually means another version
                        "difference": round(float(c.get("duration") or 0) - meta["duration"])})
    return options

class LyricChoice(BaseModel):
    id: int

@app.post("/api/songs/{video_id}/lyrics")
async def choose_lyrics(video_id: str, choice: LyricChoice):
    """Save the chosen version. A song on stage or ready in the queue switches to it as well: `applied` is
    "stage", "queue" or "saved". While that runs its entry carries `relyric`, so every screen can show progress."""
    folder, _ = song_meta(video_id)
    busy = HTTPException(409, "This song is still being prepared. Try again once it's ready.")
    if state.preparing(video_id):
        raise busy
    target = state.loaded(video_id)
    try:
        if target:
            target.update(relyric=choice.id, relyric_progress=None)
            await state.broadcast(persist=False)
        try:
            chosen = await lyrics.record(choice.id)
        except Exception as exc:
            raise lrclib_failed(exc) from exc
        if not chosen or not lyrics.STAMP.search(chosen.get("syncedLyrics") or ""):
            raise HTTPException(404, "That lyrics version is no longer available")
        raw = chosen["syncedLyrics"]
        if state.preparing(video_id):
            raise busy
        target = target or state.loaded(video_id)
        if target:
            target["relyric"] = target.get("relyric") or choice.id
            try:
                lines = await asyncio.to_thread(worker.timed_lyrics, folder, raw, stems.path(folder, "vocals"), lyrics.parse_lrc(raw),
                                                worker.reporter(state, target, choice.id, ("relyric", "relyric_progress")))
                lyrics.line_starts(lines)
            except Exception as exc:
                worker.log.exception("Could not time the chosen lyrics for %s", video_id)
                raise HTTPException(500, "Couldn't time these lyrics to the song. The old ones are still in place.") from exc
            if target.get("relyric") != choice.id:
                raise HTTPException(409, "Someone picked other lyrics for this song")
        folder, meta = song_meta(video_id)  # read again: it may have changed while the words were timed
        (folder / "lyrics.lrc").write_text(raw, encoding="utf-8")
        meta["lyrics_identity"] = [meta["artist"], meta["title"]]
        meta.pop("lyric_offset", None)  # a nudge for other lyrics no longer fits
        worker.save_meta(folder, meta)
        applied = "saved"
        if target:
            target.update(lyrics=lines, lyrics_rev=target.get("lyrics_rev", 0) + 1, offset=0)
            if target is state.current:
                applied, state.offset = "stage", 0
            elif any(item is target for item in state.upcoming):
                applied = "queue"
        return {"saved": choice.id, "applied": applied}
    finally:
        if target and target.get("relyric") == choice.id:
            del target["relyric"]
            target.pop("relyric_progress", None)
            await state.broadcast()

class VoiceEdits(BaseModel):
    voices: list[Literal["v1", "v2", "v3", "both"] | None]
    voices_edited: bool = True

@app.get("/api/songs/{video_id}/voices")
async def get_voices(video_id: str, detect: bool = False):
    """Return timed lyric lines (and their current or freshly auto-detected singer tags) for the color editor."""
    folder, _ = song_meta(video_id)
    if state.preparing(video_id):
        raise HTTPException(409, "This song is still being prepared. Try again once it's ready.")
    try:
        timed = await asyncio.to_thread(worker.load_timed_for_edit, folder)
        lines = timed["lines"]
        if detect:
            lines = await asyncio.to_thread(worker.redetect_voices, folder, lines)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"id": video_id, "voices_edited": False if detect else bool(timed.get("voices_edited")), "lines": lines}

@app.post("/api/songs/{video_id}/voices")
async def save_voices(video_id: str, edits: VoiceEdits):
    """Persist per-line singer color tags into timed.json and update the live TV/remote if loaded."""
    folder, _ = song_meta(video_id)
    if state.preparing(video_id):
        raise HTTPException(409, "This song is still being prepared. Try again once it's ready.")
    try:
        timed = await asyncio.to_thread(worker.load_timed_for_edit, folder)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    lines = timed["lines"]
    if len(edits.voices) != len(lines):
        raise HTTPException(409, "Lyrics changed; reopen singer colors and try again.")
    for line, voice in zip(lines, edits.voices):
        if voice and line.get("text"):
            line["voice"] = voice
        else:
            line.pop("voice", None)
    await asyncio.to_thread(worker.save_timed, folder, timed["key"], bool(timed.get("aligned", True)), lines, edits.voices_edited)
    target = state.loaded(video_id)
    applied = "saved"
    need_broadcast = False
    if target and len(target.get("lyrics") or []) == len(lines):
        for mem_line, voice in zip(target["lyrics"], edits.voices):
            if voice and mem_line.get("text"):
                mem_line["voice"] = voice
            else:
                mem_line.pop("voice", None)
        target["lyrics_rev"] = target.get("lyrics_rev", 0) + 1
        applied = "stage" if target is state.current else "queue"
        need_broadcast = True
    if any(edits.voices) and state.duet_mode == "off":
        state.duet_mode = "auto"
        need_broadcast = True
    if need_broadcast:
        await state.broadcast()
    return {"saved": len(lines), "applied": applied, "voices_edited": edits.voices_edited}

@app.delete("/api/songs/{video_id}")
async def delete_song(video_id: str):
    """Forget a song and delete its download; queueing it again downloads it fresh."""
    folder = CACHE / video_id
    if not youtube.ID.fullmatch(video_id) or not (folder.is_dir() or video_id in state.played):
        raise HTTPException(404, "Song not found")
    if state.queued(video_id):
        raise HTTPException(409, "Remove it from the queue first")
    state.played.pop(video_id, None)
    if folder.is_symlink():
        folder.unlink()
    elif folder.is_dir():
        await asyncio.to_thread(shutil.rmtree, folder)
    await state.broadcast()
    return {"deleted": video_id}

@app.post("/api/queue", status_code=201)
async def enqueue(song: Song):
    try:
        return await state.add(song.id, song.artist, song.title)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc

@app.post("/api/queue/next")
async def enqueue_next(song: Song):
    """Sing a song next, from Search or Recent: queued at the front, or moved there if it is already waiting."""
    try:
        return await state.add_next(song.id, song.artist, song.title)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc

@app.get("/media/{video_id}/{filename}")
async def media(video_id: str, filename: str):
    """Stems are requested by name (vocals, no_vocals) and served in whichever format is cached."""
    if not youtube.ID.fullmatch(video_id) or filename not in (*stems.NAMES, "video.mp4"):
        raise HTTPException(404)
    folder = CACHE / video_id
    path = folder / filename if filename == "video.mp4" else stems.path(folder, filename)
    if not path or not path.is_file():
        raise HTTPException(404)
    types = {".mp4": "video/mp4", ".opus": "audio/ogg", ".flac": "audio/flac", ".wav": "audio/wav"}
    return FileResponse(path, media_type=types[path.suffix])

def remote_url():
    if os.environ.get("KTVIBES_REMOTE_URL"):
        url = os.environ["KTVIBES_REMOTE_URL"].rstrip("/")
        return url if url.endswith("/remote") else url + "/remote"
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            host = sock.getsockname()[0]
    except OSError:
        host = "127.0.0.1"
    return f"http://{host}:{PORT}/remote"

@app.get("/api/config")
async def config():
    return {"remote_url": remote_url()}

@app.get("/api/qr.svg")
async def qr():
    out = io.BytesIO()
    qrcode.make(remote_url(), image_factory=qrcode.image.svg.SvgPathImage).save(out)
    return Response(out.getvalue(), media_type="image/svg+xml")

@app.websocket("/ws")
async def websocket(ws: WebSocket):
    await ws.accept()
    role = ws.query_params.get("role", "remote")
    state.clients[ws] = role
    if role == "tv" and state.player is None:
        state.player = ws  # a second TV page watches until someone turns its sound on (State.control, "audio")
    await state.broadcast()
    try:
        while True:
            message = await ws.receive_json()
            try:
                if not isinstance(message, dict):
                    raise ValueError("Expected a control object")
                for field in ("value", "delta", "position", "minutes"):
                    # Text values (guide modes) pass through; State.control converts numbers itself.
                    if isinstance(message.get(field), (int, float)) and not math.isfinite(message[field]):
                        raise ValueError("Expected a finite number")
                await state.control(message, ws)
            except (ValueError, TypeError, KeyError) as exc:
                await ws.send_json({"type": "error", "message": str(exc)})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        state.disconnect(ws)
        await state.broadcast()


def update():
    """`ktvibes update`: pull the latest version. The next `ktvibes` (uv run) installs any new dependencies."""
    import subprocess
    import sys
    git = lambda *args: subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)
    if not (ROOT / ".git").exists():
        sys.exit(f"{ROOT} is not a git checkout; download the new version from https://github.com/andyleenz/KTVibes")
    if git("status", "--porcelain", "--untracked-files=no").stdout.strip():
        sys.exit(f"{ROOT} has local changes; commit or stash them, then run ktvibes update again.")
    before = git("rev-parse", "--short", "HEAD").stdout.strip()
    pulled = git("pull", "--ff-only")
    if pulled.returncode:
        sys.exit(pulled.stderr.strip() or "git pull failed")
    after = git("rev-parse", "--short", "HEAD").stdout.strip()
    print("Already up to date." if before == after else f"Updated {before} -> {after}. Stop KTVibes if it is running, then start it again: ktvibes")

def open_browser():
    """KTVIBES_OPEN_BROWSER=1: the desktop apps set it, having no terminal to read the address from.
    Waits until KTVibes itself answers, however long a large song cache takes to load. Another program
    on the port doesn't count: KTVibes then can't listen and exits, and this daemon thread goes with it."""
    import time
    import webbrowser
    while not is_ktvibes(PORT):
        time.sleep(0.25)
    webbrowser.open(f"http://127.0.0.1:{PORT}")

def port_in_use(port):
    """Whether anything answers on this port. Checks IPv6 too: a browser may try localhost as ::1
    first and reach another program there, though KTVibes itself listens on IPv4. The short timeout
    matters on Windows, which retries a refused localhost connection for about 2 s."""
    for host in ("127.0.0.1", "::1"):
        try:
            socket.create_connection((host, port), timeout=0.25).close()
            return True
        except OSError:
            pass
    return False

def is_ktvibes(port):
    """True if KTVibes answers on this port, False if something else does, None if nothing answers
    in time (a busy KTVibes, or a program that waits for the client to speak first). Ignores
    http_proxy, which would otherwise take 127.0.0.1 too."""
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/state", timeout=3) as response:
            data = json.loads(response.read())
            return isinstance(data, dict) and "upcoming" in data
    except Exception as exc:  # not only OSError: a program that doesn't speak HTTP raises http.client errors
        if isinstance(exc, TimeoutError) or isinstance(getattr(exc, "reason", None), TimeoutError):
            return None
        return False

PORT_FILE = "server-port"  # in the cache: the port the server using that cache last listened on

def choose_port():
    """KTVIBES_PORT if set, otherwise the first free port from 8765. Exits if KTVibes already runs
    on this cache: two servers would share it and fight over the queue. A KTVIBES_REMOTE_URL names
    the port the phones use, so with one set KTVibes stays on its port too."""
    import sys
    fixed = "KTVIBES_PORT" in os.environ or "KTVIBES_REMOTE_URL" in os.environ
    def running(port):
        if os.environ.get("KTVIBES_OPEN_BROWSER") == "1":
            import webbrowser
            webbrowser.open(f"http://127.0.0.1:{port}")
        sys.exit(f"KTVibes is already running: open http://localhost:{port}")
    # The port this cache's server last used comes first: it may sit past a port freed since it started.
    # A slow answer there counts as KTVibes, busy preparing a song, rather than another program.
    with suppress(OSError, ValueError):
        last = int((CACHE / PORT_FILE).read_text())
        if port_in_use(last) and is_ktvibes(last) is not False:
            running(last)
    for port in [PORT] if fixed else range(PORT, PORT + 20):
        if not port_in_use(port):
            if port != PORT:
                print(f"Port {PORT} is in use by another program; using {port}.", flush=True)
            return port
        if is_ktvibes(port):
            running(port)
        if fixed:
            also = " (and KTVIBES_REMOTE_URL to match)" if "KTVIBES_REMOTE_URL" in os.environ else ""
            sys.exit(f"Port {PORT} is already in use by another program. Quit it, or set KTVIBES_PORT "
                     f"to a free port{also}, for example KTVIBES_PORT={PORT + 1}.")
    sys.exit(f"Ports {PORT}-{PORT + 19} are all in use. Set KTVIBES_PORT to a free port.")

def run():
    """`uv run ktvibes`: one process only, since queue state and the model live in memory."""
    import sys
    if sys.argv[1:] == ["update"]:
        return update()
    import uvicorn
    global PORT
    PORT = choose_port()
    with suppress(OSError):
        CACHE.mkdir(parents=True, exist_ok=True)
        (CACHE / PORT_FILE).write_text(str(PORT))
    if os.environ.get("KTVIBES_OPEN_BROWSER") == "1":
        import threading
        threading.Thread(target=open_browser, daemon=True).start()
    if missing := worker.missing_tools():
        # Common right after installing: the terminal predates the install and has a stale PATH.
        print(f"WARNING: {', '.join(missing)} not found on PATH. Songs can't be prepared until it is installed.\n"
              "If you just installed it, open a new terminal and run ktvibes again.", flush=True)
    print(f"TV: http://localhost:{PORT}\nPhone remote: {remote_url()}", flush=True)
    uvicorn.run(app, host="0.0.0.0", port=PORT)
