import asyncio
import hashlib
import json
import logging
import time
from pathlib import Path
import soundfile as sf
from . import align, guides, songbook, stems, whisper_align, youtube, lyrics

log = logging.getLogger(__name__)
LOOKAHEAD = 5
TIMING_VERSION = 18  # bump when alignment changes, so cached timing is rebuilt
GUIDES_VERSION = 1  # bump when guide output changes: cached timing keeps, and only the guides are redone
# (Korean romanization keeps a reading it already has, so changing it needs a TIMING_VERSION bump.)
LYRICS_VERSION = 1  # bump when LRCLIB search/matching improves, so cached misses retry right away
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
                asyncio.ensure_future(state.broadcast())
        loop.call_soon_threadsafe(apply)
    return report

def missing_tools() -> list[str]:
    """External programs KTVibes needs on PATH: ffmpeg/ffprobe for media, Node.js for YouTube extraction."""
    import shutil
    return [name for name, exe in (("ffmpeg", "ffmpeg"), ("ffprobe", "ffprobe"), ("Node.js", "node")) if not shutil.which(exe)]

def save_meta(folder: Path, meta: dict):
    temporary = folder / "meta.tmp"
    temporary.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(folder / "meta.json")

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
    temporary = folder / "timed.tmp"
    temporary.write_text(json.dumps({"key": key, "aligned": aligned, "guides": GUIDES_VERSION, "lines": lines}, ensure_ascii=False), encoding="utf-8")
    temporary.replace(folder / "timed.json")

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
    lines = lyrics.split_echoes(lines)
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

def _write_lrc(folder: Path, raw: str):
    temporary = folder / "lyrics.tmp"
    temporary.write_text(raw, encoding="utf-8")
    temporary.replace(folder / "lyrics.lrc")

def timed_plain_lyrics(folder: Path, plain_raw: str, samples_path: Path, progress=None) -> tuple[str, list[dict]]:
    """Align untimed plainLyrics to the vocal stem, build guides, and save lyrics.lrc + timed.json."""
    lines = lyrics.parse_plain(plain_raw)
    if not lines:
        raise RuntimeError("No lyric lines found to align")
    samples, rate = sf.read(samples_path, dtype="float32")
    energy = lyrics.envelope(samples, rate)
    align.align_plain(lines, samples, rate, progress=progress)
    lyrics.time_units(lines, energy)
    lines = add_guides(lines)
    lrc_raw = lyrics.format_lrc(lines)
    sha = hashlib.sha256(lrc_raw.encode()).hexdigest()
    key = f"{TIMING_VERSION}:{sha}"
    _write_lrc(folder, lrc_raw)
    save_timed(folder, key, True, lines)
    return lrc_raw, lines

def transcribe_song_lyrics(folder: Path, progress=None) -> tuple[str, list[dict]]:
    """Transcribe separated vocals with Whisper, build guides, and save lyrics.lrc + timed.json."""
    vocals = stems.path(folder, "vocals")
    if vocals is None:
        raise FileNotFoundError("Vocals stem is not ready")
    samples, rate = sf.read(vocals, dtype="float32")
    no_vocals = no_vocals_rate = None
    inst_path = stems.path(folder, "no_vocals")
    if inst_path is not None:
        try:
            no_vocals, no_vocals_rate = sf.read(inst_path, dtype="float32")
        except Exception:
            no_vocals = no_vocals_rate = None
    lines = whisper_align.transcribe_vocals(samples, rate, no_vocals=no_vocals, no_vocals_rate=no_vocals_rate, progress=progress)
    energy = lyrics.envelope(samples, rate)
    lyrics.time_units(lines, energy)
    lines = add_guides(lines)
    lrc_raw = lyrics.format_lrc(lines)
    sha = hashlib.sha256(lrc_raw.encode()).hexdigest()
    key = f"{TIMING_VERSION}:{sha}"
    _write_lrc(folder, lrc_raw)
    save_timed(folder, key, True, lines)
    return lrc_raw, lines

def auto_align_plain_enabled() -> bool:
    """Auto-align plainLyrics on GPU accelerators; keep opt-in on CPU hosts."""
    return align.is_gpu()

def auto_transcribe_enabled() -> bool:
    """Auto-transcribe missing lyrics on fast GPUs; keep opt-in via button on CPU/low-VRAM hosts."""
    return align.auto_transcribe()

def _has_lyrics_priority(item: dict) -> bool:
    status = item.get("lyrics_status")
    return status in (None, "checking", "unknown", "synced") or (status == "plain" and auto_align_plain_enabled())

def _pick_queued(items) -> dict | None:
    queued = [i for i in items if i["status"] == "queued"]
    return next((i for i in queued if _has_lyrics_priority(i)), queued[0] if queued else None)

def next_to_prepare(state) -> dict | None:
    return _pick_queued(state.upcoming)

def _extract_fetch_status(result: dict) -> str:
    return result.get("status") or ("synced" if result.get("lines") else "none")

def _local_lyrics_status(item: dict, cache: Path) -> str | None:
    folder = cache / item["id"]
    meta = songbook.read(folder / "meta.json") or {}
    identity = [item["artist"], item["title"]]
    if meta.get("lyrics_identity") == identity:
        lrc = folder / "lyrics.lrc"
        if lrc.is_file():
            try:
                if lyrics.parse_lrc(lrc.read_text(encoding="utf-8")):
                    return "synced"
            except OSError:
                pass
        if meta.get("lyrics_version") == LYRICS_VERSION and time.time() - meta.get("lyrics_checked", 0) < LYRICS_RECHECK:
            return meta.get("lyrics_status") or "none"
    return None

def _precheck_duration(item: dict, cache: Path) -> float:
    est = float(item.get("duration") or 0)
    if est > 0:
        return est
    meta = songbook.read(cache / item["id"] / "meta.json") or {}
    return float(meta.get("duration") or 0)

def _needs_precheck(item: dict, cache: Path) -> bool:
    if item["status"] != "queued" or item.get("lyrics_status") is not None:
        return False
    if _local_lyrics_status(item, cache) is not None:
        return True
    return _precheck_duration(item, cache) > 0

async def _precheck_item(state, item: dict, cache: Path, sem: asyncio.Semaphore) -> bool:
    if item["status"] != "queued" or item not in state.upcoming:
        return False
    local = _local_lyrics_status(item, cache)
    if local is not None:
        item["lyrics_status"] = local
        await state.broadcast(persist=False)
        state.wake.set()
        return True
    folder = cache / item["id"]
    meta = songbook.read(folder / "meta.json") or {}
    est_duration = _precheck_duration(item, cache)
    if est_duration <= 0:
        return False
    identity = [item["artist"], item["title"]]
    hints = (item.get("source_title") or meta.get("source_title") or "",)
    item["lyrics_status"] = "checking"
    await state.broadcast(persist=False)
    try:
        async with sem:
            if item["status"] != "queued" or item not in state.upcoming:
                return False
            result = await lyrics.fetch(*identity, est_duration, hints)
        if item["status"] == "queued" and item in state.upcoming:
            item["lyrics_status"] = _extract_fetch_status(result)
            item["_prefetched_lyrics"] = (est_duration, result)
    except Exception:
        log.debug("Lyrics pre-check unavailable for %s", item["id"], exc_info=True)
        if item["status"] == "queued" and item in state.upcoming:
            item["lyrics_status"] = "unknown"
    await state.broadcast(persist=False)
    state.wake.set()
    return True

class Removed(Exception):
    """The song left the queue while it was being prepared."""

# Video downloads still running, by video id: a song queued again reuses its download instead of starting a second.
videos = {}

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
    if video.cancelled():
        return
    if warning := video.result():
        item["video_warning"] = warning
    item["video"] = (folder / "video.mp4").is_file()
    await state.broadcast()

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
    warming = asyncio.create_task(asyncio.to_thread(warm_models))  # noqa: F841 (held so the task isn't collected)
    one_video = asyncio.Semaphore(1)
    precheck_sem = asyncio.Semaphore(2)
    prechecks: dict[str, asyncio.Task] = {}
    def schedule_prechecks():
        active = []
        window = [i for i in state.upcoming if i["status"] != "error"][:LOOKAHEAD]
        for cand in window:
            key = cand["key"]
            task = prechecks.get(key)
            if task is not None and not task.done():
                active.append(task)
                continue
            if _needs_precheck(cand, cache):
                task = start(_precheck_item(state, cand, cache, precheck_sem))
                prechecks[key] = task
                task.add_done_callback(lambda t, k=key: prechecks.pop(k, None) if prechecks.get(k) is t else None)
                active.append(task)
        return active
    async def precheck_loop():
        while True:
            state.precheck_wake.clear()
            schedule_prechecks()
            await state.precheck_wake.wait()
    start(precheck_loop())
    async def next_video(video_id, folder):
        # One at a time, so videos for a long queue don't crowd out the audio the next song needs.
        async with one_video:
            if state.queued(video_id) and state.video_download == "on":  # either may have changed during the wait
                return await asyncio.to_thread(fetch_video, video_id, folder)
    while True:
        state.wake.clear()
        active_prechecks = schedule_prechecks()
        if active_prechecks:
            await asyncio.wait(active_prechecks, timeout=8.0)
        item = next_to_prepare(state)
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
                video = videos.get(item["id"])
                if video is None or video.done():
                    video = videos[item["id"]] = start(next_video(item["id"], folder))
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
                    # Reuse a fresh pre-check result instead of issuing a second LRCLIB lookup.
                    prefetched = item.get("_prefetched_lyrics")
                    has_usable_prefetch = bool(prefetched and meta.get("duration") and abs(prefetched[0] - meta["duration"]) <= 1)
                    if not same and meta.get("duration") and not has_usable_prefetch:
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
            cached = (folder / "lyrics.lrc").read_text(encoding="utf-8") if (folder / "lyrics.lrc").is_file() else ""
            raw = ""
            lyrics_ready_timed = False
            lookup_partial = False
            lookup_failed = False
            prefetched = item.pop("_prefetched_lyrics", None)
            if same and lyrics.parse_lrc(cached):
                raw = cached
                item["lyrics"] = lyrics.parse_lrc(cached)
                item["lyrics_status"] = "synced"
                item["lyrics_source"] = meta.get("lyrics_source") or "synced"
            elif same and meta.get("lyrics_version") == LYRICS_VERSION and time.time() - meta.get("lyrics_checked", 0) < LYRICS_RECHECK:
                item["lyrics_status"] = meta.get("lyrics_status") or "none"
            else:
                try:
                    if prefetched and abs(prefetched[0] - item["duration"]) <= 1:
                        if lookup:
                            lookup.cancel()
                        result = prefetched[1]
                    elif lookup and abs(meta["duration"] - item["duration"]) <= 1:
                        result = await lookup
                    else:
                        if lookup:
                            lookup.cancel()
                        result = await lyrics.fetch(*identity, item["duration"], (meta.get("source_title") or "",))
                    raw, item["lyrics"] = result["raw"], result["lines"]
                    status = _extract_fetch_status(result)
                    plain_text = result.get("plain") or ""
                    record_id = result.get("record_id")
                    lookup_partial = bool(result.get("partial"))
                    item["lyrics_status"] = status
                    if lookup_partial:
                        pass  # LRCLIB cut the search short: sing what it found, but don't keep it as the answer
                    else:
                        # A miss is remembered for a week, so a later LRCLIB addition is still picked up.
                        meta["lyrics_identity"], meta["lyrics_checked"], meta["lyrics_version"] = identity, time.time(), LYRICS_VERSION
                        meta["lyrics_status"] = status
                        meta.pop("ai_lyrics_attempted", None)
                        meta.pop("lyric_offset", None)  # a nudge for other lyrics no longer fits
                        if result["raw"]:
                            item["lyrics_source"] = "synced"
                            meta["lyrics_source"] = "synced"
                            if record_id is not None:
                                meta["lyrics_record_id"] = record_id
                            else:
                                meta.pop("lyrics_record_id", None)
                            (folder / "lyrics.lrc").write_text(result["raw"], encoding="utf-8")
                        else:
                            meta.pop("lyrics_source", None)
                            meta.pop("lyrics_record_id", None)
                            (folder / "lyrics.lrc").unlink(missing_ok=True)
                    if not item["lyrics"] and status == "plain" and plain_text and auto_align_plain_enabled():
                        item["step"], item["progress"] = "aligning_plain", 0.0
                        await state.broadcast()
                        try:
                            _, aligned_lines = await asyncio.to_thread(
                                timed_plain_lyrics,
                                folder,
                                plain_text,
                                stems.path(folder, "vocals"),
                                reporter(state, item, "aligning_plain"),
                            )
                            lyrics.line_starts(aligned_lines)
                            item["lyrics"] = aligned_lines
                            item["lyrics_status"] = "synced"
                            item["lyrics_source"] = "plain"
                            lyrics_ready_timed = True
                            if not lookup_partial:
                                meta["lyrics_status"] = "synced"
                                meta["lyrics_source"] = "plain"
                                if record_id is not None:
                                    meta["lyrics_record_id"] = record_id
                        except Exception:
                            log.warning("Plain-lyrics alignment failed for %s", item["id"], exc_info=True)
                            item["lyrics"] = []
                            item["lyrics_status"] = "plain"
                except Exception:
                    lookup_failed = True
                    log.exception("Lyrics unavailable for %s", item["id"])
                    item["lyrics_warning"] = "Lyrics unavailable; audio is ready."
            check()
            if (
                not item.get("lyrics")
                and item.get("lyrics_status") == "none"
                and not lookup_partial
                and not lookup_failed
                and not meta.get("ai_lyrics_attempted")
                and auto_transcribe_enabled()
                and stems.path(folder, "vocals") is not None
            ):
                item["step"], item["progress"] = "transcribing", 0.0
                await state.broadcast()
                try:
                    _, ai_lines = await asyncio.to_thread(
                        transcribe_song_lyrics,
                        folder,
                        reporter(state, item, "transcribing"),
                    )
                    lyrics.line_starts(ai_lines)
                    item["lyrics"] = ai_lines
                    item["lyrics_status"] = "synced"
                    item["lyrics_source"] = "ai"
                    lyrics_ready_timed = True
                    meta["lyrics_identity"] = identity
                    meta["lyrics_checked"] = time.time()
                    meta["lyrics_version"] = LYRICS_VERSION
                    meta["lyrics_status"] = "synced"
                    meta["lyrics_source"] = "ai"
                    meta["ai_lyrics_attempted"] = True
                    meta.pop("lyrics_record_id", None)
                    meta.pop("lyric_offset", None)
                    save_meta(folder, meta)
                except ValueError as exc:
                    log.info("Auto-transcription skipped for %s: %s", item["id"], exc)
                    meta["ai_lyrics_attempted"] = True
                    if "instrumental" in str(exc).lower():
                        item["lyrics_status"] = "instrumental"
                        meta["lyrics_status"] = "instrumental"
                except Exception as exc:
                    log.warning("Auto-transcription failed for %s: %s", item["id"], exc)
            check()
            if item["lyrics"] and not lyrics_ready_timed:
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
            item["number"] = songbook.assign(cache, meta)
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
