"""Per-character/word lyric timing by forced alignment on the separated vocals.

LRCLIB gives line start times. Inside each line, torchaudio's multilingual MMS
aligner finds where each romanized character or word is sung. Lines it cannot
align confidently keep the vocal-energy estimate from lyrics.time_units.
"""
import re
import threading
import unicodedata
from functools import partial
from .lyrics import CJK, HANGUL, echo, envelope, follow_drift, japanese, line_end, romaji, romanize, split_units

_bundle = _model = None
_lock = threading.Lock()
HAN = re.compile(r"[㐀-鿿豈-﫿]")
MIN_SCORE = 0.2  # Mean token probability below this means the aligner is guessing.
LEAD = 0.1  # The aligner marks words ~0.1s after they begin; karaoke should never lag.
FITS = 0.75  # A song with this share of its lines placed is where its stamps say.
FRAME = 0.02  # Seconds per frame of the aligner's model.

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
        _model = MMS_FA.get_model().to(device).eval()
    return _bundle, _model

def warm():
    """Load the model ahead of the first song, so its preparation doesn't wait on it."""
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

def split_after(group: list[int], ends) -> list[list[int]]:
    """A run cut after each line in `ends`."""
    parts = [[]]
    for index in group:
        parts[-1].append(index)
        if index in ends:
            parts.append([])
    return [part for part in parts if part]

def song_emission(model, audio, rate: int, step: int = 6, margin: int = 1):
    """The model's letter probabilities for a whole song, in chunks about as long as a line: over 20 s chunks
    it scored Gangnam Style's lines a quarter lower, and placed 33 of them instead of 44.
    `margin` seconds either side give each chunk its context and are then dropped."""
    import torch
    device = next(model.parameters()).device
    chunks = []
    with torch.inference_mode():
        for start in range(0, len(audio), step * rate):
            low, end = max(0, start - margin * rate), min(len(audio), start + step * rate)
            clip = audio[low: end + margin * rate]
            if len(clip) < rate // 2:
                break
            skip = round((start - low) / rate / FRAME)
            chunks.append(model(clip[None].to(device))[0][0, skip: skip + round((end - start) / rate / FRAME)].cpu())
    return torch.cat(chunks)

def keep_better(lines: list[dict], first: set[int], offsets: list[float], place_all) -> set[int]:
    """Place the lines again from stamps moved by `offsets`, going back to the first try unless that places more."""
    if not any(offsets):
        return first
    before = [(line["t"], line.get("units")) for line in lines]
    # A line before an added break still ends where it did: the break is not part of it.
    breaks = {index: round(line_end(lines, index) + offsets[index], 2) for index in range(len(lines) - 1)
              if lines[index]["text"] and offsets[index + 1] - offsets[index] > 4}
    for line, offset in zip(lines, offsets):
        line["t"] = round(line["t"] + offset, 2)
        line.pop("units", None)
    second = place_all(ends=breaks)
    if len(second) > len(first):
        for index in sorted(breaks, reverse=True):
            lines.insert(index + 1, {"t": breaks[index], "text": ""})
        return {index + sum(at < index for at in breaks) for index in second}
    for line, (t, units) in zip(lines, before):
        line["t"] = t
        line.pop("units", None)
        if units:
            line["units"] = units
    return first

def align(lines: list[dict], samples, rate: int, pad: float = 0.4, progress=None, energy=None) -> set[int]:
    """Time units for every line the aligner is confident about. Returns aligned line indexes.
    progress(fraction) is called after each run of lines; `energy` is lyrics.envelope(samples), if already known."""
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

        def place(group: list[int], start: float, end: float, context: tuple[int, ...] = (), song=None):
            """Align `group`'s lines together in [start, end]; lines in `context` only steer the others.
            `song` is the whole song's emission, when there is one to reuse: running the model is the slow part."""
            clip = audio[int(start * bundle.sample_rate): int(end * bundle.sample_rate)]
            if len(clip) < bundle.sample_rate // 2:
                return
            if song is not None:
                emission = song[int(start / FRAME): int(end / FRAME)]
            else:
                with torch.inference_mode():
                    emission = model(clip[None].to(device))[0][0]
                if device.type == "mps":
                    emission = emission.cpu()  # the aligner itself runs only on the CPU or CUDA
            try:
                spans = iter(aligner(emission, tokenizer([w for index in group for w in words[index]])))
            except Exception:
                return  # Too many letters for the clip length.
            seconds = clip.shape[0] / bundle.sample_rate / emission.shape[0]
            for index in group:
                mine = [next(spans) for _ in words[index]]
                # Mean token probability below MIN_SCORE means the aligner is guessing on this line.
                if index in context or sum(s.score for word in mine for s in word) / sum(len(word) for word in mine) < MIN_SCORE:
                    continue
                timed = iter(mine)
                # A bracket or quote before the first word goes with it, not with the start of the run.
                result, last = [], start + mine[0][0].start * seconds - LEAD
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

        def place_all(progress=None, ends={}, song=None) -> set[int]:
            """Align every line; `ends` caps where some lines may end, by index."""
            finish = lambda index: min(line_end(lines, index), ends.get(index, float("inf")))
            aligned.clear()
            previous, groups = [], [part for group in runs(lines, words) for part in split_after(group, ends)]
            for done, group in enumerate(groups):
                if progress:
                    progress(done / len(groups))
                # A run split only for length re-aligns the line before it as context (its timing is kept from
                # the earlier run), so the first line of this run can't be pulled back over the end of that one.
                context = previous[-1:] if previous and previous[-1] + 1 == group[0] and previous[-1] not in ends and not echo(lines[group[0]]) else []
                previous = group
                place(context + group, max(0.0, lines[(context or group)[0]]["t"] - pad), finish(group[-1]) + pad, tuple(context), song)
            # A line the run couldn't place (a misheard or unsung line drags its score down) gets one more try
            # on its own, inside the gap its aligned neighbours leave, so it can't overlap them.
            for index in sorted(set(words) - aligned):
                before = lines[index - 1].get("units") if index - 1 in aligned and not echo(lines[index]) else None
                after = lines[index + 1].get("units") if index + 1 in aligned and not echo(lines[index + 1]) else None
                start = max(lines[index]["t"] - pad, before[-1][2] + LEAD if before else 0.0)
                end = min(finish(index) + pad, after[0][1] + LEAD if after else float("inf"))
                place([index], start, end, song=song)
            return set(aligned)

        first = place_all(progress)
        # Enhanced LRC is timed to the word already; its stamps are not ours to move.
        if len(first) >= FITS * len(words) or any(line.get("exact") for line in lines):
            return first
        # Many lines missed: a music video can run slower than the album or add a break, further than the
        # search around each stamp reaches. Match the whole song at once to see where its lines went.
        lead = [index for index in sorted(words) if not echo(lines[index])]
        song = song_emission(model, audio, bundle.sample_rate)
        try:
            spans = iter(aligner(song, tokenizer([w for index in lead for w in words[index]])))
        except Exception:
            return first  # Too many letters for the song's length.
        found = {}
        for index in lead:
            mine = [next(spans) for _ in words[index]]
            score = sum(s.score for word in mine for s in word) / sum(len(word) for word in mine)
            found[index] = (mine[0][0].start * FRAME - LEAD, score)
        return keep_better(lines, first, follow_drift(lines, found, envelope(samples, rate) if energy is None else energy),
                           partial(place_all, song=song))
