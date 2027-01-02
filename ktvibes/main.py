import asyncio
from contextlib import asynccontextmanager, suppress
import io
import json
import os
import shutil
import time
from pathlib import Path
import socket
import math
import qrcode
import qrcode.image.svg
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from .queue import State
from . import align, lyrics, songbook, stems, worker, youtube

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
    duration: float | None = Field(default=None, ge=0, le=7200)
    source_title: str = Field(default="", max_length=400)

    @field_validator("artist", "title")
    @classmethod
    def nonempty(cls, value):
        value = value.strip()
        if not value:
            raise ValueError("Artist and title must not be blank")
        return value

class ProbeItem(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{11}$")
    artist: str = Field(default="", max_length=200)
    title: str = Field(min_length=1, max_length=300)
    duration: float | None = Field(default=None, ge=0, le=7200)
    source_title: str = Field(default="", max_length=400)

class ProbeRequest(BaseModel):
    items: list[ProbeItem] = Field(max_length=12)

@app.post("/api/search/lyrics-status")
async def search_lyrics_status(req: ProbeRequest):
    """Lightweight batched LRCLIB availability probe for visible search results."""
    statuses: dict[str, str] = {}
    to_probe: list[ProbeItem] = []
    for item in req.items:
        folder = CACHE / item.id
        local = None
        if (folder / "lyrics.lrc").is_file():
            local = "synced"
        elif (folder / "meta.json").is_file():
            meta = songbook.read(folder / "meta.json") or {}
            if (
                meta.get("lyrics_version") == worker.LYRICS_VERSION
                and time.time() - meta.get("lyrics_checked", 0) < worker.LYRICS_RECHECK
            ):
                local = meta.get("lyrics_status") or "none"
        if local is not None:
            statuses[item.id] = local
        else:
            to_probe.append(item)
    if to_probe:
        results = await asyncio.gather(
            *(
                lyrics.probe(
                    item.artist,
                    item.title,
                    item.duration,
                    (item.source_title,) if item.source_title else (),
                )
                for item in to_probe
            ),
            return_exceptions=True,
        )
        for item, result in zip(to_probe, results):
            statuses[item.id] = result if isinstance(result, str) else "unknown"
    return {"statuses": statuses}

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
                               "thumbnail": f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg", "prepared": prepared,
                               "number": meta.get("number"), "has_lyrics": (meta_path.parent / "lyrics.lrc").is_file(),
                               "lyrics_source": meta.get("lyrics_source")}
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

def song_lookup_meta(video_id: str) -> tuple[Path, dict]:
    """Like song_meta(), but also resolves queued songs before meta.json exists on disk."""
    if not youtube.ID.fullmatch(video_id):
        raise HTTPException(404, "Song not found")
    folder = CACHE / video_id
    if (folder / "meta.json").is_file():
        return song_meta(video_id)
    item = state.loaded(video_id) or state.waiting(video_id)
    if item:
        return folder, {
            "artist": item["artist"],
            "title": item["title"],
            "duration": float(item.get("duration") or 0),
            "source_title": item.get("source_title") or "",
        }
    raise HTTPException(404, "Song not found")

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
    folder, meta = song_lookup_meta(video_id)
    current = (folder / "lyrics.lrc").read_text(encoding="utf-8") if (folder / "lyrics.lrc").is_file() else ""
    try:
        found = await (lyrics.search(q.strip(), meta["duration"]) if q.strip() else
                       lyrics.candidates(meta["artist"], meta["title"], meta["duration"], (meta.get("source_title") or "",), exhaustive=True, include_plain=True))
    except Exception as exc:
        raise lrclib_failed(exc) from exc
    options = []
    if not q.strip() and current and meta.get("lyrics_source") == "ai":
        ai_lines = [line["text"] for line in lyrics.parse_lrc(current) if line.get("text")]
        if ai_lines:
            options.append({
                "id": "ai",
                "source": "ai",
                "track": "Generated from vocals (Whisper)",
                "artist": meta.get("artist") or "",
                "album": "",
                "language": lyrics.LANGUAGES[lyrics.script(current)],
                "lines": len(ai_lines),
                "preview": ai_lines[:2],
                "current": True,
                "synced": True,
                "difference": 0,
            })
    for c in found:
        synced = lyrics.is_synced(c)
        raw = (c.get("syncedLyrics") or "") if synced else (c.get("plainLyrics") or "")
        lines = [line["text"] for line in (lyrics.parse_lrc(raw) if synced else lyrics.parse_plain(raw)) if line.get("text")]
        is_current = bool(current) and ((synced and raw == current) or (meta.get("lyrics_record_id") is not None and c.get("id") == meta.get("lyrics_record_id")))
        options.append({"id": c.get("id"), "track": c.get("trackName"), "artist": c.get("artistName"), "album": c.get("albumName"),
                        "language": lyrics.LANGUAGES[lyrics.script(raw)], "lines": len(lines), "preview": lines[:2], "current": is_current,
                        "synced": synced,
                        # seconds longer (+) or shorter than this song: a big gap usually means another version
                        "difference": round(float(c.get("duration") or 0) - meta["duration"]) if meta.get("duration") else 0})
    return options

class LyricChoice(BaseModel):
    id: int

@app.post("/api/songs/{video_id}/lyrics")
async def choose_lyrics(video_id: str, choice: LyricChoice):
    """Save the chosen version. A song on stage or ready in the queue switches to it as well: `applied` is
    "stage", "queue" or "saved". While that runs its entry carries `relyric`, so every screen can show progress."""
    folder, meta = song_lookup_meta(video_id)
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
        synced = bool(chosen and lyrics.is_synced(chosen))
        plain_only = bool(chosen and lyrics.is_plain_only(chosen))
        if not synced and not plain_only:
            raise HTTPException(404, "That lyrics version is no longer available")
        if state.preparing(video_id):
            raise busy
        vocals = stems.path(folder, "vocals")
        if plain_only:
            if vocals is None:
                raise HTTPException(409, "Wait until vocal separation finishes to align unsynced lyrics.")
            target = target or state.loaded(video_id)
            if target:
                target["relyric"] = target.get("relyric") or choice.id
                progress_cb = worker.reporter(state, target, choice.id, ("relyric", "relyric_progress"))
            else:
                progress_cb = None
            try:
                _, lines = await asyncio.to_thread(worker.timed_plain_lyrics, folder, chosen["plainLyrics"], vocals, progress_cb)
                lyrics.line_starts(lines)
            except Exception as exc:
                worker.log.exception("Could not align unsynced lyrics for %s", video_id)
                raise HTTPException(500, "Couldn't align these lyrics to the song. The old ones are still in place.") from exc
            if target and target.get("relyric") != choice.id:
                raise HTTPException(409, "Someone picked other lyrics for this song")
            folder, meta = song_meta(video_id)
            meta["lyrics_identity"] = [meta["artist"], meta["title"]]
            meta["lyrics_source"] = "plain"
            meta["lyrics_record_id"] = choice.id
            meta["lyrics_status"] = "synced"
            meta["lyrics_version"] = worker.LYRICS_VERSION
            meta["lyrics_checked"] = time.time()
            meta.pop("lyric_offset", None)
            worker.save_meta(folder, meta)
            applied = "saved"
            if target:
                target.update(lyrics=lines, lyrics_rev=target.get("lyrics_rev", 0) + 1, lyrics_status="synced", lyrics_source="plain", offset=0)
                if target is state.current:
                    applied, state.offset = "stage", 0
                elif any(item is target for item in state.upcoming):
                    applied = "queue"
            return {"saved": choice.id, "applied": applied}
        raw = chosen["syncedLyrics"]
        target = target or state.loaded(video_id)
        if not target and vocals is None:
            folder.mkdir(parents=True, exist_ok=True)
            existing = songbook.read(folder / "meta.json") or {}
            merged = {**meta, **existing} if isinstance(existing, dict) else dict(meta)
            merged["artist"] = merged.get("artist") or meta["artist"]
            merged["title"] = merged.get("title") or meta["title"]
            if meta.get("duration") and not merged.get("duration"):
                merged["duration"] = meta["duration"]
            if meta.get("source_title") and not merged.get("source_title"):
                merged["source_title"] = meta["source_title"]
            (folder / "lyrics.lrc").write_text(raw, encoding="utf-8")
            merged["lyrics_identity"] = [merged["artist"], merged["title"]]
            merged["lyrics_source"] = "synced"
            merged["lyrics_record_id"] = choice.id
            merged["lyrics_status"] = "synced"
            merged["lyrics_version"] = worker.LYRICS_VERSION
            merged["lyrics_checked"] = time.time()
            merged.pop("lyric_offset", None)
            worker.save_meta(folder, merged)
            waiting = state.waiting(video_id)
            if waiting:
                waiting["lyrics_status"] = "synced"
                waiting["lyrics_source"] = "synced"
                waiting.pop("_prefetched_lyrics", None)
                state.wake.set()
                await state.broadcast()
                return {"saved": choice.id, "applied": "queue"}
            return {"saved": choice.id, "applied": "saved"}
        if target:
            target["relyric"] = target.get("relyric") or choice.id
            try:
                lines = await asyncio.to_thread(worker.timed_lyrics, folder, raw, vocals, lyrics.parse_lrc(raw),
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
        meta["lyrics_source"] = "synced"
        meta["lyrics_record_id"] = choice.id
        meta["lyrics_status"] = "synced"
        meta["lyrics_version"] = worker.LYRICS_VERSION
        meta["lyrics_checked"] = time.time()
        meta["ai_lyrics_attempted"] = True
        meta.pop("lyric_offset", None)  # a nudge for other lyrics no longer fits
        worker.save_meta(folder, meta)
        applied = "saved"
        if target:
            target.update(lyrics=lines, lyrics_rev=target.get("lyrics_rev", 0) + 1, lyrics_status="synced", lyrics_source="synced", offset=0)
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

@app.post("/api/songs/{video_id}/lyrics/transcribe")
async def transcribe_lyrics(video_id: str):
    """Whisper vocal transcription (auto on fast GPUs, opt-in button on CPU/low-VRAM), gated by vocal energy checks."""
    if not align.can_transcribe():
        raise HTTPException(400, "Vocal transcription requires Whisper (stable-ts) to be installed.")
    folder, _ = song_meta(video_id)
    if state.preparing(video_id):
        raise HTTPException(409, "This song is still being prepared. Try again once it's ready.")
    if stems.path(folder, "vocals") is None:
        raise HTTPException(409, "Vocals stem is not ready yet.")
    target = state.loaded(video_id)
    try:
        if target:
            target.update(relyric="transcribe", relyric_progress=None)
            await state.broadcast(persist=False)
            progress_cb = worker.reporter(state, target, "transcribe", ("relyric", "relyric_progress"))
        else:
            progress_cb = None
        try:
            _, lines = await asyncio.to_thread(worker.transcribe_song_lyrics, folder, progress_cb)
            lyrics.line_starts(lines)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(409, str(exc)) from exc
        if target and target.get("relyric") != "transcribe":
            raise HTTPException(409, "Someone picked other lyrics for this song")
        folder, meta = song_meta(video_id)
        meta["lyrics_identity"] = [meta["artist"], meta["title"]]
        meta["lyrics_source"] = "ai"
        meta["lyrics_status"] = "synced"
        meta["lyrics_version"] = worker.LYRICS_VERSION
        meta["lyrics_checked"] = time.time()
        meta["ai_lyrics_attempted"] = True
        meta.pop("lyrics_record_id", None)
        meta.pop("lyric_offset", None)
        worker.save_meta(folder, meta)
        applied = "saved"
        if target:
            target.update(lyrics=lines, lyrics_rev=target.get("lyrics_rev", 0) + 1, lyrics_status="synced", lyrics_source="ai", offset=0)
            if target is state.current:
                applied, state.offset = "stage", 0
            elif any(item is target for item in state.upcoming):
                applied = "queue"
        return {"applied": applied, "lines": len(lines)}
    finally:
        if target and target.get("relyric") == "transcribe":
            del target["relyric"]
            target.pop("relyric_progress", None)
            await state.broadcast()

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

def _song_details(song: Song) -> dict:
    details = {}
    if song.duration and song.duration > 0:
        details["duration"] = song.duration
    if song.source_title.strip():
        details["source_title"] = song.source_title.strip()
    return details

@app.post("/api/queue", status_code=201)
async def enqueue(song: Song):
    try:
        return await state.add(song.id, song.artist, song.title, **_song_details(song))
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc

@app.post("/api/queue/next")
async def enqueue_next(song: Song):
    """Sing a song next, from Search or Recent: queued at the front, or moved there if it is already waiting."""
    try:
        return await state.add_next(song.id, song.artist, song.title, **_song_details(song))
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
    return {
        "remote_url": remote_url(),
        "gpu": align.is_gpu(),
        "can_transcribe": align.can_transcribe(),
        "auto_transcribe": align.auto_transcribe(),
    }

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
