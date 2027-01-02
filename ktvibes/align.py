"""Per-character/word lyric timing by forced alignment on the separated vocals.

LRCLIB gives line start times. Inside each line, torchaudio's multilingual MMS
aligner finds where each romanized character or word is sung. Lines it cannot
align confidently keep the vocal-energy estimate from lyrics.time_units.
"""
import logging
import os
import re
import threading
import unicodedata
from . import whisper_align
from .lyrics import CJK, HANGUL, echo, japanese, line_end, romaji, romanize, split_units

log = logging.getLogger(__name__)

_bundle = _model = None
_lock = threading.Lock()
HAN = re.compile(r"[㐀-鿿豈-﫿]")
MIN_SCORE = 0.2  # Mean token probability below this means the aligner is guessing.
LEAD = 0.1  # The aligner marks words ~0.1s after they begin; karaoke should never lag.

def spoken_letters(units: list[str]) -> list[str]:
    """Romanize each unit into the aligner's a-z alphabet ('' when nothing is sung)."""
    from pypinyin import Style, lazy_pinyin
    text = "".join(units)
    han = iter(lazy_pinyin("".join(HAN.findall(text)), style=Style.NORMAL))
    out = []
    for unit in units:
        parts = []
        for char in unit:
            if HAN.match(char):
                parts.append(next(han))
            elif HANGUL.match(char):
                parts.extend(romanize(char))
            else:
                parts.append(unicodedata.normalize("NFKD", char))
        out.append(re.sub(r"[^a-z']", "", "".join(parts).lower().replace("’", "'")))
    return out

def _load():
    global _bundle, _model
    if _model is None:
        import torch
        from torchaudio.pipelines import MMS_FA
        _bundle = MMS_FA
        # Apple's GPU runs the speech model about twice as fast as the CPU, with the same timings.
        device = "cuda" if torch.cuda.is_available() else "mps" if torch.backends.mps.is_available() else "cpu"
        if device == "cuda" and whisper_align._model is not None:
            try:
                free_bytes, _ = torch.cuda.mem_get_info()
                if free_bytes < 1.5 * 1024**3:
                    log.info("Low free CUDA VRAM (%.2f GiB) with Whisper loaded; loading MMS on CPU", free_bytes / 1024**3)
                    device = "cpu"
            except Exception:
                pass
        _model = MMS_FA.get_model().to(device).eval()
    return _bundle, _model

def backend() -> str:
    """Select the forced-alignment backend: 'whisper' or 'mms'."""
    choice = os.environ.get("KTVIBES_ALIGNER", "auto").strip().lower()
    if choice == "mms":
        return "mms"
    if choice == "whisper":
        if whisper_align.is_available():
            return "whisper"
        log.warning("KTVIBES_ALIGNER=whisper requested but stable-ts is not installed; falling back to MMS")
        return "mms"
    return "whisper" if whisper_align.should_use_auto() else "mms"

def is_gpu() -> bool:
    """True when the selected compute device is a GPU accelerator rather than CPU."""
    return whisper_align._select_device().strip().lower() != "cpu"

def can_transcribe() -> bool:
    """True when Whisper vocal transcription is available (auto on fast GPUs, opt-in button otherwise)."""
    return whisper_align.can_transcribe()

def auto_transcribe() -> bool:
    """True when hardware is fast enough to auto-transcribe missing lyrics during preparation."""
    return whisper_align.should_auto_transcribe()

def warm():
    """Load the model ahead of the first song, so its preparation doesn't wait on it."""
    if backend() == "whisper":
        try:
            whisper_align.warm()
            return
        except Exception:
            log.exception("Could not preload Whisper alignment model; falling back to MMS")
    with _lock:
        _load()

def runs(lines: list[dict], words: dict[int, list[str]], longest: float = 30) -> list[list[int]]:
    """Consecutive lines to align together, so the sung audio (not the LRC stamps) decides where one
    line ends and the next begins. A run breaks at an instrumental gap (an empty line), at lines that
    can't be aligned, and before it grows past `longest` seconds. A backing-vocal line, sung over the
    lead, is aligned on its own."""
    groups, current = [], []
    for index, line in enumerate(lines):
        if index not in words or echo(line):
            if current:
                groups.append(current)
            current = []
            if index in words:
                groups.append([index])
            continue
        if current and line_end(lines, index) - lines[current[0]]["t"] > longest:
            groups.append(current)
            current = []
        current.append(index)
    return groups + ([current] if current else [])

def align(lines: list[dict], samples, rate: int, pad: float = 0.4, progress=None) -> set[int]:
    """Time units for every line the aligner is confident about. Returns aligned line indexes.
    progress(fraction) is called after each run of lines."""
    if backend() == "whisper":
        try:
            return whisper_align.align(lines, samples, rate, progress=progress)
        except Exception:
            log.warning("Whisper alignment failed; falling back to MMS", exc_info=True)
    return _align_mms(lines, samples, rate, pad=pad, progress=progress)

def _align_mms(lines: list[dict], samples, rate: int, pad: float = 0.4, progress=None) -> set[int]:
    """Align lines using torchaudio's multilingual MMS forced aligner."""
    import torch
    import torchaudio.functional as F
    with _lock:
        bundle, model = _load()
        device = next(model.parameters()).device
        mono = torch.as_tensor(samples, dtype=torch.float32)
        mono = mono.mean(dim=1) if mono.ndim == 2 else mono
        audio = F.resample(mono, rate, bundle.sample_rate)
        tokenizer, aligner = bundle.get_tokenizer(), bundle.get_aligner()
        is_japanese = japanese(lines)
        units, letters = {}, {}
        for index, line in enumerate(lines):
            if not line["text"] or line.get("exact"):
                continue  # Enhanced LRC already has real word timing.
            units[index] = split_units(line["text"])
            # Japanese is aligned on its romaji; kana have no a-z letters of their own.
            letters[index] = [re.sub(r"[^a-z']", "", r.lower()) for r in romaji(units[index])] if is_japanese else spoken_letters(units[index])
        words = {index: [w for w in found if w] for index, found in letters.items() if any(found)}
        aligned = set()

        def place(group: list[int], start: float, end: float, context: tuple[int, ...] = ()):
            """Align `group`'s lines together in [start, end]; lines in `context` only steer the others."""
            clip = audio[int(start * bundle.sample_rate): int(end * bundle.sample_rate)]
            if len(clip) < bundle.sample_rate // 2:
                return
            with torch.inference_mode():
                emission, _ = model(clip[None].to(device))
            if device.type == "mps":
                emission = emission.cpu()  # the aligner itself runs only on the CPU or CUDA
            try:
                spans = iter(aligner(emission[0], tokenizer([w for index in group for w in words[index]])))
            except Exception:
                return  # Too many letters for the clip length.
            seconds = clip.shape[0] / bundle.sample_rate / emission.shape[1]
            for index in group:
                mine = [next(spans) for _ in words[index]]
                # Mean token probability below MIN_SCORE means the aligner is guessing on this line.
                if index in context or sum(s.score for word in mine for s in word) / sum(len(word) for word in mine) < MIN_SCORE:
                    continue
                timed = iter(mine)
                result, last = [], start
                for unit, letter in zip(units[index], letters[index]):
                    if letter:
                        word = next(timed)
                        a, b = start + word[0].start * seconds - LEAD, start + word[-1].end * seconds - LEAD
                        result.append([unit, round(a, 2), round(b, 2)])
                        last = b
                    else:
                        result.append([unit, round(last, 2), round(last, 2)])  # punctuation/space
                lines[index]["units"] = result
                aligned.add(index)

        previous, groups = [], runs(lines, words)
        for done, group in enumerate(groups):
            if progress:
                progress(done / len(groups))
            # A run split only for length re-aligns the line before it as context (its timing is kept from
            # the earlier run), so the first line of this run can't be pulled back over the end of that one.
            context = previous[-1:] if previous and previous[-1] + 1 == group[0] and not echo(lines[group[0]]) else []
            previous = group
            place(context + group, max(0.0, lines[(context or group)[0]]["t"] - pad), line_end(lines, group[-1]) + pad, tuple(context))
        # A line the run couldn't place (a misheard or unsung line drags its score down) gets one more try
        # on its own, inside the gap its aligned neighbours leave, so it can't overlap them.
        for index in sorted(set(words) - aligned):
            before = lines[index - 1].get("units") if index - 1 in aligned and not echo(lines[index]) else None
            after = lines[index + 1].get("units") if index + 1 in aligned and not echo(lines[index + 1]) else None
            start = max(lines[index]["t"] - pad, before[-1][2] + LEAD if before else 0.0)
            end = min(line_end(lines, index) + pad, after[0][1] + LEAD if after else float("inf"))
            place([index], start, end)
        return aligned

def _interpolate_unaligned(lines: list[dict], aligned: set[int], duration: float, floor_t: float = 0.0) -> None:
    whisper_align.interpolate_unaligned(lines, aligned, duration, floor_t=floor_t)

def _align_mms_plain(lines: list[dict], samples, rate: int, progress=None) -> set[int]:
    """Align untimed plainLyrics across the full song using MMS_FA in 30 s emission chunks."""
    import torch
    import torchaudio.functional as F
    with _lock:
        bundle, model = _load()
        device = next(model.parameters()).device
        mono = torch.as_tensor(samples, dtype=torch.float32)
        mono = mono.mean(dim=1) if mono.ndim == 2 else mono
        audio = F.resample(mono, rate, bundle.sample_rate)
        sr = bundle.sample_rate
        duration = audio.shape[0] / sr
        tokenizer, aligner = bundle.get_tokenizer(), bundle.get_aligner()
        is_japanese = japanese(lines)
        units, letters = {}, {}
        for index, line in enumerate(lines):
            if not line.get("text"):
                continue
            units[index] = split_units(line["text"])
            letters[index] = [re.sub(r"[^a-z']", "", r.lower()) for r in romaji(units[index])] if is_japanese else spoken_letters(units[index])
        words = {index: [w for w in found if w] for index, found in letters.items() if any(found)}
        if not words:
            raise RuntimeError("No lyric lines found to align")
        chunk_samples = 30 * sr
        chunks = [audio[i:i + chunk_samples] for i in range(0, len(audio), chunk_samples)]
        chunks = [c for c in chunks if len(c) >= sr // 2]
        if not chunks:
            raise RuntimeError("Audio is too short to align")
        emits = []
        for idx, clip in enumerate(chunks):
            if progress:
                progress(round(0.85 * idx / len(chunks), 3))
            with torch.inference_mode():
                emission, _ = model(clip[None].to(device))
            emits.append(emission[0].cpu())
        full_emit = torch.cat(emits, dim=0)
        ordered = sorted(words)
        flat_words = [w for index in ordered for w in words[index]]
        spans = iter(aligner(full_emit, tokenizer(flat_words)))
        seconds = duration / full_emit.shape[0]
        aligned = set()
        for index in ordered:
            mine = [next(spans) for _ in words[index]]
            total_len = sum(len(word) for word in mine)
            if not total_len or sum(s.score for word in mine for s in word) / total_len < MIN_SCORE:
                continue
            timed = iter(mine)
            result, last = [], 0.0
            for unit, letter in zip(units[index], letters[index]):
                if letter:
                    word = next(timed)
                    a, b = max(0.0, word[0].start * seconds - LEAD), max(0.0, word[-1].end * seconds - LEAD)
                    result.append([unit, round(a, 2), round(max(a, b), 2)])
                    last = max(a, b)
                else:
                    result.append([unit, round(last, 2), round(last, 2)])
            lines[index]["units"] = result
            lines[index]["t"] = result[0][1]
            aligned.add(index)
        if len(aligned) < max(1, len(words) // 4):
            raise RuntimeError("Could not align unsynced lyrics to the vocals")
        _interpolate_unaligned(lines, aligned, duration)
        if progress:
            progress(1.0)
        return aligned

def align_plain(lines: list[dict], samples, rate: int, progress=None) -> set[int]:
    """Align untimed plainLyrics to vocals using Whisper when available, else MMS_FA."""
    if backend() == "whisper":
        try:
            return whisper_align.align_plain(lines, samples, rate, progress=progress)
        except Exception:
            log.warning("Whisper plain-lyrics alignment failed; falling back to MMS", exc_info=True)
    return _align_mms_plain(lines, samples, rate, progress=progress)
