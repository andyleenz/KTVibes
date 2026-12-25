import asyncio
from contextlib import suppress
import hashlib
import json
import logging
import time
from pathlib import Path
import soundfile as sf
from . import align, guides, songbook, stems, youtube, lyrics

log = logging.getLogger(__name__)
TIMING_VERSION = 11  # bump when alignment changes, so cached timing is rebuilt
GUIDES_VERSION = 1  # bump when guide output changes: cached timing keeps, and only the guides are redone
# (Korean romanization keeps a reading it already has, so changing it needs a TIMING_VERSION bump.)
LYRICS_RECHECK = 7 * 86400  # a song LRCLIB had no lyrics for is looked up again after this long
STARTED = time.time()  # energy-only timing (aligner failed) cached before this run is retried once

def separate(source, destination, progress=None):
    # Keep model imports off the server startup path.
    from .separate import separate as separate_audio
    return separate_audio(source, destination, progress)

def reporter(state, item, step, fields=("step", "progress")):
    """Progress callback for worker threads: while `step` is the one on show (in the entry's first field, the fraction in the second), record the fraction; broadcast at most twice a second."""
    loop, last = asyncio.get_running_loop(), [0.0]
    def report(fraction):
        def apply():
            if item.get(fields[0]) != step:
                return
            item[fields[1]] = fraction
            if loop.time() - last[0] >= 0.5:
                last[0] = loop.time()
                asyncio.ensure_future(state.broadcast(persist=False))
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(apply)
    return report

def missing_tools() -> list[str]:
    """External programs KTVibes needs on PATH: ffmpeg/ffprobe for media, Node.js for YouTube extraction."""
    import shutil
    return [name for name, exe in (("ffmpeg", "ffmpeg"), ("ffprobe", "ffprobe"), ("Node.js", "node")) if not shutil.which(exe)]

def save_meta(folder: Path, meta: dict):
    songbook.write_json(folder / "meta.json", meta, indent=2)

def fetch_video(video_id, folder):
    """Runs alongside the audio work; a missing video only means the stage background."""
    try:
        youtube.download_video(video_id, folder)
    except Exception:
        log.exception("Video unavailable for %s", video_id)
        return "Video unavailable; using the stage background."

def add_guides(lines: list[dict]) -> list[dict]:
    """Every pronunciation guide; each writes only its own unit slots, so cached lines can be redone."""
    return lyrics.add_kana(lyrics.add_jyutping(guides.add_hangul(lyrics.add_korean_romanization(lyrics.add_pinyin(lyrics.add_romaji(lines))))))

def save_timed(folder: Path, key: str, aligned: bool, lines: list[dict]):
    songbook.write_json(folder / "timed.json", {"key": key, "aligned": aligned, "guides": GUIDES_VERSION, "lines": lines})

def timed_lyrics(folder: Path, raw: str, samples_path: Path, lines: list[dict], progress=None) -> list[dict]:
    """Word timing and guides for these lyrics, reused from timed.json when the LRC text is unchanged."""
    key = f"{TIMING_VERSION}:{hashlib.sha256(raw.encode()).hexdigest()}"
    try:
        cached = json.loads((folder / "timed.json").read_text(encoding="utf-8"))
        # Energy-only timing (the aligner failed) is retried once per run, not on every play.
        usable = cached.get("key") == key and (cached.get("aligned", True) or (folder / "timed.json").stat().st_mtime >= STARTED)
        lines_cached = cached["lines"] if usable else None
    except (OSError, ValueError, KeyError, AttributeError):
        lines_cached = None
    if lines_cached is not None:
        if cached.get("guides") != GUIDES_VERSION:
            # Guides are quick to redo: songs cached before a guide changed get them without aligning again.
            # Failing that (say, a read-only cache) still leaves the timing, which is the slow part.
            try:
                add_guides(lines_cached)
                save_timed(folder, key, cached.get("aligned", True), lines_cached)
            except Exception:
                log.exception("Could not refresh the guides for %s", folder.name)
        return lines_cached
    samples, rate = sf.read(samples_path, dtype="float32")
    energy = lyrics.envelope(samples, rate)
    if shift := lyrics.find_shift(lines, energy):
        log.info("Lyrics for %s shifted %+.2fs to match the vocals", folder.name, shift)
        lyrics.shift_lines(lines, shift)
    if any(moved := lyrics.shift_sections(lines, energy)):
        log.info("Lyric sections for %s moved %s to match the vocals", folder.name, moved)
    aligned = True
    try:
        # Forced alignment on the vocals; lines it cannot place keep the energy estimate.
        align.align(lines, samples, rate, progress=progress)
    except Exception:
        log.exception("Forced alignment unavailable for %s", folder.name)
        aligned = False
    lyrics.time_units(lines, energy)
    lines = add_guides(lines)
    save_timed(folder, key, aligned, lines)
    return lines

class Removed(Exception):
    """The song left the queue while it was being prepared."""

def warm_models():
    """Both models take seconds to load; load them while the server starts, not when the first song is queued."""
    from . import separate as separation
    for name, load in (("separation", separation.warm), ("alignment", align.warm)):
        try:
            load()
        except Exception:
            log.exception("Could not preload the %s model", name)

async def add_video(state, item, folder: Path, video):
    """Songs don't wait for their video: the TV starts on the stage background and shows it once it lands."""
    await asyncio.wait({video})  # not `await video`: other entries for this song may share the download
    if video.cancelled() or video.exception():
        return
    if item is not state.current and item not in state.upcoming:
        return
    if warning := video.result():
        item["video_warning"] = warning
    item["video"] = (folder / "video.mp4").is_file()
    await state.broadcast(persist=False)

async def run(state, cache: Path):
    background = set()  # video downloads and what follows them; they outlive their song's preparation, not the server
    try:
        await prepare(state, cache, background)
    finally:
        for task in list(background):
            task.cancel()

async def prepare(state, cache: Path, background: set):
    def start(work):
        task = asyncio.create_task(work)
        background.add(task)
        task.add_done_callback(background.discard)
        return task
    start(asyncio.to_thread(warm_models))
    one_video = asyncio.Semaphore(1)
    # Video downloads still running, by video id: a song queued again reuses its download instead of starting a second.
    videos = {}
    async def next_video(video_id, folder):
        # One at a time, so videos for a long queue don't crowd out the audio the next song needs.
        async with one_video:
            if state.queued(video_id) and state.video_download == "on":  # either may have changed during the wait
                return await asyncio.to_thread(fetch_video, video_id, folder)
    while True:
        state.wake.clear()
        item = next((i for i in state.upcoming if i["status"] == "queued"), None)
        if item is None:
            await state.wake.wait()
            continue
        folder = cache / item["id"]
        def check():
            # A removed song stops holding up the queue; a download already running finishes on its own.
            if item is not state.current and item not in state.upcoming:
                raise Removed
        lookup = ending = None
        try:
            folder.mkdir(parents=True, exist_ok=True)
            meta_path = folder / "meta.json"
            meta = songbook.read(meta_path) or {}
            identity = [item["artist"], item["title"]]
            same = meta.get("lyrics_identity") == identity
            # The (larger, optional) video downloads alongside, and may land after the song has started.
            if state.video_download == "on" and not (folder / "video.mp4").is_file():
                video_id = item["id"]
                video = videos.get(video_id)
                if video is None or video.done():
                    video = videos[video_id] = start(next_video(video_id, folder))
                    video.add_done_callback(lambda t, vid=video_id: videos.pop(vid, None) if videos.get(vid) is t else None)
                start(add_video(state, item, folder, video))
            if not stems.ready(folder):
                # Songs cached as WAV or FLAC convert in seconds instead of separating again.
                gain = await asyncio.to_thread(stems.migrate, folder, meta.get("stem_gain"))
                if gain is None:
                    if not (folder / "audio.m4a").is_file():
                        item["status"], item["step"], item["progress"] = "downloading", "audio", 0.0
                        await state.broadcast()
                        meta.update(await asyncio.to_thread(youtube.download, item["id"], folder, reporter(state, item, "audio")))
                        check()
                    # On a first play YouTube already knows the title and approximate duration.
                    # Leave existing lyric caches alone and wait for the stems if duration is unknown.
                    if not same and meta.get("duration"):
                        lookup = asyncio.create_task(lyrics.fetch(*identity, meta["duration"], (meta.get("source_title") or "",)))
                    item["status"], item["step"], item["progress"] = "separating", "vocals", 0.0
                    await state.broadcast()
                    meta["separation_seconds"], gain = await asyncio.to_thread(separate, folder / "audio.m4a", folder, reporter(state, item, "vocals"))
                meta["stem_gain"] = gain
                save_meta(folder, meta)  # the gain must survive even if a later step fails
            check()
            item["duration"] = sf.info(stems.path(folder, "no_vocals")).duration
            # Where the song stops, before any trailing silence: Classic scores it there. Remembered per stem
            # file, and left unset (the TV waits for the file's end) if a stem can't be read.
            stamps = [p.stat().st_mtime for name in stems.NAMES if (p := stems.path(folder, name))]
            meta.pop("music_end", None)  # the old instrumental-only value
            known = meta.get("song_end")
            if stamps and not (isinstance(known, list) and len(known) == 2 and known[0] == stamps):
                ending = asyncio.create_task(asyncio.to_thread(stems.song_end, folder))
            item["gain"] = float(meta.get("stem_gain") or 1)
            item["status"], item["step"], item["progress"] = "syncing", None, None
            await state.broadcast()
            cached = (folder / "lyrics.lrc").read_text(encoding="utf-8", errors="replace") if (folder / "lyrics.lrc").is_file() else ""
            raw = ""
            if same and (parsed := lyrics.parse_lrc(cached)):
                raw = cached
                item["lyrics"] = parsed
            elif same and time.time() - meta.get("lyrics_checked", 0) < LYRICS_RECHECK:
                pass  # LRCLIB had none recently; "Lyrics language…" on the remote still searches
            else:
                try:
                    if lookup and abs(meta["duration"] - item["duration"]) <= 1:
                        result = await lookup
                    else:
                        if lookup:
                            lookup.cancel()
                        result = await lyrics.fetch(*identity, item["duration"], (meta.get("source_title") or "",))
                    raw, item["lyrics"] = result["raw"], result["lines"]
                    if result.get("partial"):
                        pass  # LRCLIB cut the search short: sing what it found, but don't keep it as the answer
                    else:
                        # A miss is remembered for a week, so a later LRCLIB addition is still picked up.
                        meta["lyrics_identity"], meta["lyrics_checked"] = identity, time.time()
                        meta.pop("lyric_offset", None)  # a nudge for other lyrics no longer fits
                        if result["raw"]:
                            (folder / "lyrics.lrc").write_text(result["raw"], encoding="utf-8")
                        else:
                            (folder / "lyrics.lrc").unlink(missing_ok=True)
                except Exception:
                    log.exception("Lyrics unavailable for %s", item["id"])
                    item["lyrics_warning"] = "Lyrics unavailable; audio is ready."
            check()
            if item["lyrics"]:
                item["step"], item["progress"] = "timing", 0.0
                await state.broadcast()
                try:
                    item["lyrics"] = await asyncio.to_thread(timed_lyrics, folder, raw, stems.path(folder, "vocals"), item["lyrics"], reporter(state, item, "timing"))
                    lyrics.line_starts(item["lyrics"])  # cheap, so kept out of the timing cache
                except Exception:
                    log.exception("Word timing unavailable for %s", item["id"])
            check()
            if ending:
                end = await ending
                known = meta["song_end"] = [stamps, end] if end else None
            if stamps and known:
                item["music_end"] = known[1]
            item["video"] = (folder / "video.mp4").is_file()
            item["offset"] = float(meta.get("lyric_offset") or 0)
            meta.update(duration=item["duration"], artist=item["artist"], title=item["title"])
            item["number"] = await asyncio.to_thread(songbook.assign, cache, meta)
            save_meta(folder, meta)
            check()
            item["status"], item["step"], item["progress"] = "ready", None, None
            state.promote()
        except Removed:
            # Undoing the removal puts it back as queued, to be prepared again (fast from cache).
            log.info("Stopped preparing %s: removed from the queue", item["id"])
            item["status"], item["step"], item["progress"] = "queued", None, None
        except Exception as exc:
            log.exception("Preparation failed for %s", item["id"])
            item["status"] = "error"
            missing = missing_tools()
            # A missing ffmpeg or Node.js surfaces as an obscure "WinError 2"; say what to fix instead.
            item["error"] = f"{' and '.join(missing)} not found. Install, open a new terminal, restart KTVibes, then Retry." if missing else youtube.explain(exc)
            state.promote()
        finally:
            # A failed separation or removal can leave a lookup or silence scan outstanding.
            pending = [task for task in (lookup, ending) if task is not None]
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        await state.broadcast()
