"""Unicode LRC support. Run: uv run python -m ktvibes.lyrics ARTIST TITLE SECONDS"""
import asyncio
import difflib
import functools
import itertools
import json
import math
import re
import sys
import time
import unicodedata
import weakref

STAMP = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")
VOICE = re.compile(r"(v\d+):\s*")
WORD_STAMP = re.compile(r"<(\d+):(\d+(?:\.\d+)?)>")
# Chinese/Japanese/Korean highlight per character; other scripts per word.
CJK = "\u1100-\u11ff\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef"
UNIT = re.compile(rf"[{CJK}]\s*|[^\s{CJK}]+\s*|\s+")

def split_units(text: str) -> list[str]:
    return UNIT.findall(text)

# A timed unit is [text, from, to], then one slot per pronunciation guide; kana also keeps its ruby group in slot 7.
GUIDE_SLOTS = {"latin": 3, "jyutping": 5, "hangul": 4, "kana": 6}

def put(unit: list, slot: int, *values):
    """Write a guide's slots and leave the others alone, so guides can be added in any order."""
    unit.extend([""] * (slot + len(values) - len(unit)))
    unit[slot:slot + len(values)] = values

def weight(unit: str) -> int:
    """Rough sung length: one per CJK character, one per vowel group in other words."""
    return max(1, len(re.findall(r"[aeiouyà-ÿ]+", unit, re.I))) if re.search(rf"[^\s{CJK}]", unit) else 1

def parse_lrc(raw: str) -> list[dict]:
    offset = re.search(r"\[offset:([+-]?\d+)\]", raw, re.I)
    shift = int(offset[1]) / 1000 if offset else 0
    lines = []
    for line in raw.splitlines():
        stamps = STAMP.findall(line)
        body = STAMP.sub("", line).strip()
        # Enhanced LRC: "<mm:ss.xx>word" gives real per-word timing.
        # Enhanced LRC duet tags ("v1:", "v2:") name the singer; keep them out of the text.
        voice = VOICE.match(body)
        body = body[voice.end():] if voice else body
        pieces = WORD_STAMP.split(body)
        text = "".join(pieces[::3]).strip()
        marks = [(pieces[i + 2], max(0, int(pieces[i]) * 60 + float(pieces[i + 1]) + shift)) for i in range(1, len(pieces) - 2, 3)]
        # A trailing empty "<mm:ss>" marks when the last word ends.
        words = [[w, start, marks[k + 1][1] if k + 1 < len(marks) else None] for k, (w, start) in enumerate(marks) if w]
        for minute, second in stamps:
            entry = {"t": max(0, int(minute) * 60 + float(second) + shift), "text": text}
            if voice:
                entry["voice"] = voice[1]
            if words and len(stamps) == 1:
                entry["units"], entry["exact"] = [list(w) for w in words], True
            lines.append(entry)
    lines.sort(key=lambda line: line["t"])
    for line, following in zip(lines, lines[1:] + [None]):
        units = line.get("units")
        if units:
            for unit, after in zip(units, units[1:] + [None]):
                if unit[2] is None:
                    unit[2] = after[1] if after else min(following["t"] if following else unit[1] + 1, unit[1] + 1.5)
    return lines

def has_plain_lyrics(raw: str) -> bool:
    """True when untimed lyric text contains at least one spoken line."""
    for line in (raw or "").splitlines():
        body = STAMP.sub("", line).strip()
        if body and any(ch.isalnum() for ch in body):
            return True
    return False

def parse_plain(raw: str) -> list[dict]:
    """Parse unsynced plainLyrics into timed-placeholder line dicts."""
    lines = []
    for line in (raw or "").splitlines():
        body = STAMP.sub("", line).strip()
        if body:
            voice = re.match(r"^(v\d+|both):\s*", body, re.I)
            text = (body[voice.end():] if voice else body).strip()
            if text:
                entry = {"t": 0.0, "text": text}
                if voice:
                    entry["voice"] = voice[1].lower()
                lines.append(entry)
    return lines

def format_lrc(lines: list[dict]) -> str:
    """Serialize aligned lyric lines into standard [MM:SS.xx] LRC format."""
    out = []
    for line in lines:
        text = (line.get("text") or "").strip()
        if not text:
            continue
        units = line.get("units")
        t = units[0][1] if units else line.get("t", 0.0)
        cs = round(max(0.0, float(t)) * 100)
        minutes, rem = divmod(cs, 6000)
        seconds, centis = divmod(rem, 100)
        out.append(f"[{minutes:02d}:{seconds:02d}.{centis:02d}] {text}")
    return "\n".join(out)

def is_synced(candidate: dict) -> bool:
    """True when an LRCLIB record carries real synced timestamps."""
    return bool(STAMP.search(candidate.get("syncedLyrics") or ""))

def is_plain_only(candidate: dict) -> bool:
    """True when a non-instrumental LRCLIB record has usable plainLyrics but no synced timestamps."""
    return not is_synced(candidate) and not candidate.get("instrumental") and has_plain_lyrics(candidate.get("plainLyrics") or "")

def record_text(candidate: dict) -> str:
    """Preferred lyric body for script detection: syncedLyrics when valid, else plainLyrics."""
    return (candidate.get("syncedLyrics") or "") if is_synced(candidate) else (candidate.get("plainLyrics") or "")

def add_pinyin(lines: list[dict]) -> list[dict]:
    """Append tone-marked pinyin to each unit; whole-line context picks polyphone readings (还是 hái, 了解 liǎo)."""
    from pypinyin import Style, lazy_pinyin
    for line in lines:
        units = line.get("units")
        if not units or line.get("lang") == "ja" or not re.search(r"[\u3400-\u9fff\uf900-\ufaff]", line["text"]):
            continue
        text = "".join(u[0] for u in units)
        readings = iter(lazy_pinyin(text, style=Style.TONE, errors=lambda s: [""] * len(s)))
        for unit in units:
            put(unit, 3, " ".join(filter(None, (next(readings) for _ in unit[0]))))
    return lines

KANA_CHARS = re.compile(r"[\u3040-\u30ff]")
SMALL_KANA = set("ゃゅょぁぃぅぇぉゎャュョァィゥェォヮ")
@functools.cache
def kakasi():
    import pykakasi  # slow to import, so only when a Japanese song turns up
    return pykakasi.kakasi()

@functools.lru_cache(maxsize=4096)
def convert(text: str) -> tuple[dict, ...]:
    """kakasi's segments for this text; romaji and kana both read each line, so it is converted once."""
    return tuple(kakasi().convert(text))

def positions(units: list[str]) -> tuple[str, list[int]]:
    """The line's text, and which unit each of its characters belongs to."""
    return "".join(units), [i for i, unit in enumerate(units) for _ in unit]

def japanese(lines: list[dict]) -> bool:
    """Kana anywhere marks a Japanese song, so its kanji-only lines are read as Japanese too."""
    return any(KANA_CHARS.search(line["text"]) for line in lines)

def romaji(units: list[str]) -> list[str]:
    """Hepburn reading per unit. A kanji word's reading goes on its first character; kana are read
    one by one, with small kana (きゃ kya) and っ (doubles the next consonant) joined to their neighbour."""
    text, owner = positions(units)
    out, position = [""] * len(units), 0
    for segment in convert(text):
        word, reading = segment["orig"], segment["hepburn"]
        if KANA_CHARS.search(word) and not HAN.search(word):
            chars = list(word)
            for k, char in enumerate(chars):
                if char in SMALL_KANA or char == "ー" or not KANA_CHARS.match(char):
                    continue
                pair = char + (chars[k + 1] if k + 1 < len(chars) and chars[k + 1] in SMALL_KANA else "")
                sound = "" if char in "っッ" else convert(pair)[0]["hepburn"]
                if k and chars[k - 1] in "っッ" and sound:
                    sound = sound[0] + sound
                if position + k < len(owner):
                    out[owner[position + k]] += sound
        elif HAN.search(word) and reading.strip() and position < len(owner):
            out[owner[position]] += reading
        position += len(word)
    return [r.strip() for r in out]

def add_romaji(lines: list[dict]) -> list[dict]:
    """Append romaji to each unit of a Japanese song; marks its lines so the Chinese guides skip them."""
    if not japanese(lines):
        return lines
    for line in lines:
        units = line.get("units")
        line["lang"] = "ja"
        if not units:
            continue
        for unit, reading in zip(units, romaji([u[0] for u in units])):
            if not re.search(r"[A-Za-z]", unit[0]):
                put(unit, 3, reading)
    return lines

HIRAGANA = str.maketrans({chr(c): chr(c - 0x60) for c in range(0x30A1, 0x30F7)})  # katakana -> hiragana, as kakasi reads it

def kana(units: list[str]) -> list[tuple[str, int | None]]:
    """(hiragana reading, ruby group) per unit. Each kanji run of a word is one group, read as a whole
    (名前 なまえ can't be split per character) with the reading on its first unit; okurigana stay bare
    (思い出 おもいで -> 思 おも, 出 で). A group is named by where it starts in the line."""
    text, owner = positions(units)
    starts = list(itertools.accumulate(map(len, units), initial=0))  # where each unit begins in the line
    out, position = [("", None)] * len(units), 0
    for segment in convert(text):
        word, reading = segment["orig"], segment["hira"]
        if HAN.search(word) and text.startswith(word, position):
            runs = re.findall(r"[\u3040-\u30ff]+|[^\u3040-\u30ff]+", word)  # kanji runs and kana runs
            match = re.fullmatch("".join("(.+?)" if HAN.search(r) else f"({re.escape(r.translate(HIRAGANA))})" for r in runs), reading)
            at = position
            # Okurigana the reading doesn't echo (a rare kakasi spelling) leave the word as one group.
            for run, sound in zip(runs, match.groups()) if match else [(word, reading)]:
                first, last = owner[at], owner[at + len(run) - 1]
                # A group must start and end on unit edges; a CJK unit carries its trailing space.
                if HAN.search(run) and starts[first] == at and text[at:starts[last] + len(units[last])].rstrip() == run:
                    out[first:last + 1] = [(sound, at)] + [("", at)] * (last - first)
                at += len(run)
        position += len(word)
    return out

def add_kana(lines: list[dict]) -> list[dict]:
    """Store hiragana for kanji as unit[6] and its ruby group as unit[7], for the "kana" guide (Japanese songs only)."""
    if not japanese(lines):
        return lines
    for line in lines:
        units = line.get("units")
        if not units:
            continue
        for unit, (reading, group) in zip(units, kana([u[0] for u in units])):
            put(unit, 6, reading, group)
    return lines

# Characters that appear in written Cantonese but hardly ever in Mandarin lyrics.
CANTONESE = re.compile(r"[嘅咗唔冇佢啲喺嚟嘢噉哋睇諗啱乜嗰攞畀嗮揾搵嘥瞓攰咩㗎噃]")

def cantonese(lines: list[dict]) -> bool:
    """Written-Cantonese characters on a few lines mark a Cantopop song (one stray character is not enough)."""
    return sum(1 for line in lines if CANTONESE.search(line["text"])) >= 2

def add_jyutping(lines: list[dict]) -> list[dict]:
    """Store Cantonese jyutping as unit[5] for Chinese characters, for the "jyutping" guide."""
    import ToJyutping
    for line in lines:
        units = line.get("units")
        if not units or line.get("lang") == "ja" or not re.search(r"[\u3400-\u9fff\uf900-\ufaff]", line["text"]):
            continue
        readings = iter(ToJyutping.get_jyutping_list("".join(u[0] for u in units)))
        for unit in units:
            sounds = [next(readings, (None, None))[1] for _ in unit[0]]
            put(unit, 5, " ".join(filter(None, sounds)))
    return lines

HANGUL = re.compile(r"[\uac00-\ud7a3]")
# Revised Romanization of Korean, per jamo.
INITIALS = "g kk n d tt r m b pp s ss  j jj ch k t p h".split(" ")
VOWELS = "a ae ya yae eo e yeo ye o wa wae oe yo u wo we wi yu eu ui i".split()
FINALS = ["", "k", "k", "k", "n", "n", "n", "t", "l", "k", "m", "l", "l", "l", "p", "l", "m", "p", "p", "t", "t", "ng", "t", "t", "k", "t", "p", "t"]
@functools.cache
def g2p():
    from g2pk2 import G2p  # slow to start, so only when a line has Korean to read
    return G2p()

def needs_reading(unit: list) -> bool:
    """Hangul with no romanization yet (another guide may have filled slot 3 already)."""
    return bool(HANGUL.search(unit[0])) and not (len(unit) > 3 and unit[3])

def romanize(syllables: str) -> list[str]:
    """Romanize Hangul syllables as sung. Input should already be the pronounced form."""
    out, previous_final = [], 0
    for char in syllables:
        code = ord(char) - 0xAC00
        initial, vowel, final = code // 588, code % 588 // 28, code % 28
        onset = "l" if initial == 5 and previous_final == 8 else INITIALS[initial]  # ㄹㄹ -> ll
        out.append(onset + VOWELS[vowel] + FINALS[final])
        previous_final = final
    return out

def add_korean_romanization(lines: list[dict]) -> list[dict]:
    """Romanize each Korean syllable from its sung pronunciation (눈물이 -> nun mu ri, 못하게 -> mo ta ge)."""
    for line in lines:
        units = line.get("units")
        # Lines with no Hangul still to read are skipped, so a song without Korean never loads G2P.
        if not units or not any(map(needs_reading, units)):
            continue
        written = HANGUL.findall(line["text"])
        spoken = HANGUL.findall(g2p()(line["text"]))
        # If sound changes altered the syllable count, fall back to the written form.
        readings = iter(romanize("".join(spoken if len(spoken) == len(written) else written)))
        for unit in units:
            syllables = HANGUL.findall(unit[0])
            if needs_reading(unit):
                put(unit, 3, " ".join(next(readings) for _ in syllables))
            elif syllables:
                for _ in syllables:
                    next(readings)
    return lines

def envelope(samples, rate: int, hop: float = 0.05):
    """RMS of the (mono) vocal stem in hop-second frames."""
    import numpy as np
    mono = np.asarray(samples, dtype=np.float32)
    mono = mono.mean(axis=1) if mono.ndim == 2 else mono
    size = max(1, int(rate * hop))
    frames = mono[: len(mono) // size * size].reshape(-1, size)
    return np.sqrt((frames ** 2).mean(axis=1))

def onsets(energy, hop: float = 0.05):
    """Per frame: how much singing follows it (the next second) compared with just before it (half a second).
    Frames whose following second runs past the audio are left out."""
    import numpy as np
    energy = np.asarray(energy)
    active = (energy > np.percentile(energy, 95) * 0.15).astype(float)
    total = np.concatenate([[0.0], np.cumsum(active)])
    after, before = int(1 / hop), int(0.5 / hop)
    frames = np.arange(len(active) - after + 1)
    # A line sung in the first half second has less silence before it to compare with, not none:
    # scoring it -1 made a song that opens on its first word look misplaced as stamped.
    ahead = np.maximum(frames - before, 0)
    return (total[frames + after] - total[frames]) / after - (total[frames] - total[ahead]) / np.maximum(frames - ahead, 1)

def onset_scorer(energy, hop: float = 0.05):
    """score(starts, shift, fit): how much singing follows the shifted stamps compared with just before
    them, averaged over the lines whose windows fit in the audio; -1 when fewer than `fit` of them do."""
    import numpy as np
    onset = onsets(energy, hop)
    def score(starts, shift, fit):
        frames = np.round((starts + shift) / hop).astype(int)
        frames = frames[(frames >= 0) & (frames < len(onset))]
        if not len(frames) or len(frames) < fit * len(starts):
            return -1.0
        return float(np.mean(onset[frames]))
    return score

def nearest_peak(shifts, scores) -> int:
    """Index of the best shift, preferring the smallest of the peaks nearly as good. Lines sung at a steady
    pace also fit when shifted a whole line early or late (Fix You: -2 s scored 0.50, -8.95 s 0.63)."""
    best = int(scores.argmax())
    peaks = [i for i in range(1, len(scores) - 1) if scores[i] >= scores[i - 1] and scores[i] >= scores[i + 1]
             and scores[i] >= scores[best] * 2 / 3]
    return min(peaks + [best], key=lambda i: (abs(shifts[i]), -scores[i]))

def find_shift(lines: list[dict], energy, hop: float = 0.05, limit: float = 30.0) -> float:
    """Seconds to add to every stamp so the lines start where the vocals do.

    LRCLIB records follow the album track, and a music video often adds an intro;
    alignment only searches near each line, so it cannot recover a whole-song shift.
    """
    import numpy as np
    starts = np.array([line["t"] for line in lines if line["text"]])
    if len(starts) < 10 or not len(energy):
        return 0.0
    score = onset_scorer(energy, hop)
    in_place = score(starts, 0.0, 0.75)

    def search(shifts):
        # A shift that pushes many lines out of the audio is not a fit.
        scores = np.array([score(starts, shift, 0.75) for shift in shifts])
        best = nearest_peak(shifts, scores)
        # Measured on cached songs: correct stamps score 0.26-0.55 as they are, while a
        # music video 3.3 s late scored 0.01 as is and 0.33 shifted; noise stays below 0.25.
        # Offsets under a second are left to per-line alignment.
        if scores[best] < 0.25 or in_place > scores[best] / 2 or abs(shifts[best]) < 1:
            return 0.0
        return round(float(shifts[best]), 2)

    if shift := search(np.arange(-limit, limit + hop / 2, hop)):
        return shift
    # A long music-video intro can push the singing past `limit` (Adele's Hello sings from ~81 s, its LRC
    # from 5.8 s). Later shifts are searched only when the stamps fit badly as they are and nothing fits
    # nearer, so a song that already fits can't latch onto a far repeat of its chorus.
    later = len(energy) * hop - starts[0]
    if in_place >= 0.25:
        return 0.0
    if later > limit and (shift := search(np.arange(limit + hop, later + hop / 2, hop))):
        return shift
    return silent_intro(starts, energy, hop)

def silent_intro(starts, energy, hop: float = 0.05) -> float:
    """Seconds from the first stamp to the first sustained singing, when the opening lines fall in silence.

    Lines sung without a pause leave no onsets to match, so a longer intro goes unnoticed (BIGBANG's Lies:
    stamped from 17.2 s, sung nonstop from 40.6 s, and no shift scored above 0.09)."""
    import numpy as np
    energy = np.asarray(energy)
    loud = np.percentile(energy, 95)
    window = int(3 / hop)
    active = energy > loud * 0.15
    if len(active) < window:
        return 0.0
    # Three seconds mostly sung: a word or two spoken over the intro is not the song starting.
    total = np.concatenate([[0], np.cumsum(active)])
    sustained = np.flatnonzero(active[:len(active) - window + 1] & (total[window:] - total[:-window] >= window * 0.7))
    if not len(sustained):
        return 0.0
    begin = sustained[0] * hop
    # Softly sung lines are quiet, not silent: only stamps with next to nothing under them count.
    silent = sum(energy[int(a / hop):int(b / hop) + 1].max() < loud * 0.05
                 for a, b in zip(starts, starts[1:]) if b <= begin)
    shift = begin - starts[0]
    if silent < 3 or starts[-1] + shift >= len(energy) * hop:
        return 0.0
    return round(float(shift), 2)

def line_scores(lines: list[dict], energy, hop: float, reach: int):
    """Onset score of each line at every shift of -reach..reach frames; NaN where the line leaves the audio
    (a real onset can score -1: sung just before, silent after)."""
    import numpy as np
    onset = onsets(energy, hop)
    at = np.round(np.array([line["t"] for line in lines]) / hop).astype(int)[:, None] + np.arange(-reach, reach + 1)
    inside = (at >= 0) & (at < len(onset))
    return np.where(inside, onset[np.clip(at, 0, len(onset) - 1)], np.nan) if len(onset) else np.full(at.shape, np.nan)

def shift_sections(lines: list[dict], energy, hop: float = 0.05, limit: float = 10.0, change: float = 5.0, per_second: float = 0.5) -> list[float]:
    """Move whole sections (lines between instrumental gaps) that the vocals sing earlier or later.

    A music video can cut or lengthen a break, so everything after it is off by the same amount
    (Fix You's video drops ~7 s after the first chorus). The shifts for all sections are chosen together:
    each line that clearly starts on singing counts one, and each change of shift between sections costs
    `change` plus `per_second` for every second it moves, so an edit is only found where it pays off over
    the lines after it, and the smaller of two fits wins: lines sung at a steady pace also fit a whole line
    early or late (好心分手, lines ~4.2 s apart: 12 lines start on singing at +0.75 s, 13 at -3.45 s).
    One misleading section can't move on its own and drag every later one along with it. Returns the shift given to each section."""
    import numpy as np
    if not len(energy):
        return []
    # A gap (empty line) moves with the section it ends.
    sections = []
    for line in lines:
        if line["text"] and (not sections or not sections[-1][-1]["text"]):
            sections.append([])
        if sections:
            sections[-1].append(line)
    if not sections:
        return []
    reach = int(round(limit / hop))
    offsets = np.arange(-reach, reach + 1)
    # Each line counts once, as a clear onset (+1), nothing (0), or outside the audio (-1), so faint noise
    # summed over a long verse can't outweigh a change. A tenth of the score itself centres a fit on the
    # sharpest onsets: a line still counts a quarter second late, and the cost of moving would stop there.
    sung = [[line for line in section if line["text"]] for section in sections]
    def evidence(group):
        raw = line_scores(group, energy, hop, reach)
        return np.where(np.isnan(raw), -1.0, (raw >= 0.5) + 0.1 * np.nan_to_num(raw)).sum(axis=0)
    scores = [evidence(group) for group in sung]
    distance = np.abs(offsets[:, None] - offsets[None, :]) * hop  # [previous shift, this shift]
    cost = np.where(distance > 0, change + per_second * distance, 0.0)
    best = scores[0] - cost[reach]  # the stamps as given (offset 0) come first
    back = []
    for index in range(1, len(sections)):
        # A section can't move back over the start of the previous section's last line, though keeping the
        # previous section's shift is always allowed: the stamps themselves are in order.
        room = (sung[index][0]["t"] - sung[index - 1][-1]["t"] - 1) / hop
        allowed = (offsets[:, None] <= offsets[None, :] + room) | (distance == 0)
        total = np.where(allowed, best[:, None] - cost, -np.inf)
        back.append(total.argmax(axis=0))
        best = scores[index] + total.max(axis=0)
    chosen = [int(best.argmax())]
    for step in reversed(back):
        chosen.append(int(step[chosen[-1]]))
    # Offsets under a second are left to per-line alignment. Dropping one can bring a section within a
    # second of the one before; that section then keeps the previous shift, as the search always allows.
    moved = [round(float(offsets[k] * hop), 2) if abs(offsets[k] * hop) >= 1 else 0.0 for k in reversed(chosen)]
    for index in range(1, len(moved)):
        if sung[index][0]["t"] + moved[index] < sung[index - 1][-1]["t"] + moved[index - 1] + 1:
            moved[index] = moved[index - 1]
    for section, shift in zip(sections, moved):
        shift_lines(section, shift)
    return moved

def shift_lines(lines: list[dict], shift: float) -> list[dict]:
    for line in lines:
        line["t"] = round(max(0.0, line["t"] + shift), 2)
        for unit in line.get("units") or []:
            unit[1], unit[2] = round(max(0.0, unit[1] + shift), 2), round(max(0.0, unit[2] + shift), 2)
    return lines

ECHO = re.compile(r"^\s*[(（][^()（）]*[)）]\s*$")
TRAILING_ECHO = re.compile(r"^(.*\S)\s*([(（][^()（）]+[)）])\s*$")

def echo(line: dict) -> bool:
    """A line wholly in brackets is a backing vocal ("(Caught in the undertow)"), often sung over the lead line."""
    return bool(ECHO.match(line.get("text") or ""))

def is_standalone_echo(lines: list[dict], index: int, min_gap: float = 1.2) -> bool:
    """True when a wholly parenthesized line sits in its own sequential LRC slot rather than overlapping a neighbor."""
    line = lines[index]
    if not echo(line) or line.get("split_echo"):
        return False
    prev_t = next((lines[j]["t"] for j in range(index - 1, -1, -1) if lines[j].get("text")), None)
    next_t = next((lines[j]["t"] for j in range(index + 1, len(lines)) if lines[j].get("text")), None)
    if prev_t is not None and line["t"] - prev_t < min_gap:
        return False
    if next_t is not None and next_t - line["t"] < min_gap:
        return False
    return True

def split_echoes(lines: list[dict]) -> list[dict]:
    """Split a trailing multi-word or 3+ CJK/Hangul parenthesized backing vocal into its own echo line."""
    out: list[dict] = []
    for index, line in enumerate(lines):
        text = line.get("text") or ""
        if not text or line.get("exact") or echo(line):
            out.append(line)
            continue
        match = TRAILING_ECHO.match(text)
        if not match:
            out.append(line)
            continue
        lead, bracket = match.group(1).strip(), match.group(2).strip()
        inner = bracket[1:-1].strip()
        has_lead = bool(re.search(rf"[A-Za-z0-9{CJK}]", lead))
        is_substantive = len(inner.split()) >= 2 or len(re.findall(rf"[{CJK}]", inner)) >= 3
        if not has_lead or not is_substantive:
            out.append(line)
            continue
        lead_w = sum(weight(u) for u in split_units(lead)) or 1
        inner_w = sum(weight(u) for u in split_units(inner)) or 1
        end_t = line_end(lines, index)
        echo_t = round(line["t"] + max(0.0, end_t - line["t"]) * (lead_w / (lead_w + inner_w)), 2)
        out.append({**line, "text": lead})
        out.append({"t": echo_t, "text": bracket, "split_echo": True})
    return out

def line_end(lines: list[dict], index: int, longest: float = 15) -> float:
    """Where a line's singing must end: the next lead line's stamp. A backing-vocal line overlaps the lead,
    so it does not cut the line before it short."""
    line = lines[index]
    following = (l["t"] for l in lines[index + 1:] if echo(line) or not echo(l))
    return min(next(following, line["t"] + 8), line["t"] + longest)

def line_starts(lines: list[dict], lead: float = 0.3) -> list[dict]:
    """When each line takes over on the TV, from its sung words rather than its LRC stamp.

    A stamp can come before the previous line's last word is sung ("bark after dark"
    ends at 29.33, the next stamp is 29.03) or after a line's first word; a line
    becomes active shortly before its first word, but not before the previous
    line's last word ends, and never after its own first word.

    A backing-vocal line overlaps the lead, so it neither waits for the lead to finish nor holds
    up the next lead line; `over` names the lead line it is sung over, which the TV keeps lit.
    """
    previous_end = previous_start = 0.0
    lead_index = None
    for index, line in enumerate(lines):
        units = line.get("units")
        first = units[0][1] if units else line["t"]
        backing = echo(line)
        overlapping = backing and (
            bool(line.get("split_echo"))
            or not units
            or (lead_index is not None and first < previous_end)
        )
        start = min(max(first - lead if units else first, 0 if overlapping else previous_end), first)
        line["start"] = previous_start = round(max(start, previous_start), 2)
        line.pop("over", None)
        if overlapping and lead_index is not None:
            line["over"] = lead_index
        else:
            lead_index, previous_end = index, units[-1][2] if units else line["t"]
    return lines

def time_units(lines: list[dict], energy, hop: float = 0.05) -> list[dict]:
    """Spread each line's characters/words over the time the vocal stem is audible.

    LRCLIB is mostly line-timed; the separated vocals tell us when singing
    happens inside each line, so the wipe pauses on breaths and gaps.
    """
    import numpy as np
    energy = np.asarray(energy)
    floor = float(np.percentile(energy, 95)) * 0.04 if len(energy) else 0
    for index, line in enumerate(lines):
        if line.get("units") or not line["text"]:
            continue
        units = split_units(line["text"])
        backing = echo(line)
        if index + 1 < len(lines):
            next_line = lines[index + 1]
            next_units = next_line.get("units")
            next_boundary = max(next_line["t"], next_units[0][1]) if next_units else next_line["t"]
        else:
            next_boundary = line["t"] + 8
        if backing:
            prev = lines[index - 1].get("units") if index else None
            start = round(max(line["t"], prev[-1][2] - 0.3), 2) if prev else line["t"]
            natural = min(4.5, max(1.8, sum(weight(u) for u in units) * 0.35))
            audio_end = len(energy) * hop if len(energy) else start + natural
            if next_boundary - start >= 1.5:
                end = min(audio_end, next_boundary, start + natural + 1.0)
            else:
                end = min(audio_end, max(min(next_boundary, start + natural + 1.0), start + natural))
        else:
            end = min(next_boundary, line["t"] + 15)
            # LRC stamps often come before the previous line is finished: start after its last aligned word.
            previous = lines[index - 1].get("units") if index else None
            start = min(max(line["t"], previous[-1][2] if previous else 0), end - 0.5) if end - line["t"] > 0.5 else line["t"]
        window = energy[int(start / hop): max(int(start / hop) + 1, int(end / hop))]
        active = window > max(floor, float(np.percentile(window, 90)) * 0.25) if len(window) else window
        if not backing and previous and start <= previous[-1][2] + 0.1 and len(active) >= 20:
            tail_n = max(1, int(round(0.4 / hop)))
            gap_n = max(1, int(round(0.5 / hop)))
            total_act = int(active.sum())
            for g0 in range(min(tail_n + 1, len(active) - gap_n)):
                if not active[g0:g0 + gap_n].any():
                    if int(active[g0 + gap_n:].sum()) >= max(4, (total_act * 3) // 4):
                        active = active.copy()
                        active[:g0 + gap_n] = False
                    break
        if active.sum() < 4:
            active = np.ones(max(1, int(min(end - start, len(units) * 0.4) / hop)), bool)
        clock = np.cumsum(active) * hop  # singing time elapsed at each frame end
        total = clock[-1]
        weights = np.cumsum([0] + [weight(u) for u in units]) / sum(weight(u) for u in units)
        def at(fraction, side):
            # "right": first frame singing past this point (a unit starts when singing resumes);
            # "left": frame where this point is reached (a unit ends when its singing finishes).
            frame = int(np.searchsorted(clock, fraction * total + (1e-9 if side == "right" else -1e-9), side))
            return round(start + min(frame, len(clock) - 1) * hop + (hop if side == "left" else 0), 2)
        timed = []
        for i, unit in enumerate(units):
            if weights[i + 1] == 0:
                u_start = u_end = at(0.0, "right")
            elif weights[i + 1] == weights[i]:
                u_start = u_end = at(weights[i], "left")
            else:
                u_start = at(weights[i], "right")
                u_end = max(u_start, at(weights[i + 1], "left"))
            timed.append([unit, u_start, u_end])
        line["units"] = timed
    return lines

def variants(name: str) -> list[str]:
    """'아이유(IU)' -> ['아이유(IU)', '아이유', 'IU']; '安靜 Silence' -> [..., '安靜', 'Silence'].

    LRCLIB often stores only one script of a bilingual name.
    """
    parts = [name, *re.split(r"\s*[(（]\s*|\s*[)）]\s*", name)]
    parts += re.findall(rf"[{CJK}][{CJK}\s]*", name) + re.findall(rf"[^\s{CJK}()（）][^{CJK}()（）]*", name)
    return list(dict.fromkeys(p.strip() for p in parts if p.strip()))

NATIVE = re.compile(rf"[{CJK}]")
KANA = re.compile(r"[぀-ヿ]")
HAN = re.compile(r"[一-鿿]")
LANGUAGES = {"ko": "Korean", "ja": "Japanese", "zh": "Chinese", "latin": "Latin script"}

def script(text: str) -> str:
    """The script lyrics are written in. Kana marks Japanese even beside kanji; Han alone is Chinese."""
    hangul, kana, han = len(HANGUL.findall(text)), len(KANA.findall(text)), len(HAN.findall(text))
    if not hangul + kana + han:
        return "latin"
    if hangul >= kana + han:
        return "ko"
    return "ja" if kana else "zh"

def wanted_script(*hints: str) -> str | None:
    """The song's own language, judged from its artist, title and YouTube title; None if they are all Latin."""
    found = script(" ".join(hints))
    return None if found == "latin" else found

def native(candidate: dict, want: str | None = None) -> bool:
    """Lyrics in the wanted script (any CJK script when unknown), rather than romanized or another language."""
    found = script(record_text(candidate))
    return found == want if want else found != "latin"

def rank(candidate: dict, titles: list[str], duration: float, want: str | None = None) -> tuple:
    track = candidate.get("trackName", "").casefold()
    return (not any(t.casefold() in track for t in titles), "instrumental" in track, not is_synced(candidate),
            want is not None and not native(candidate, want), abs(float(candidate["duration"]) - duration))

FILLER = {"the", "and", "feat", "ft", "dj", "mc"}

def name_key(name: str) -> str:
    """A name for loose comparison: no case, accents, spaces or punctuation."""
    bare = "".join(c for c in unicodedata.normalize("NFKD", name.casefold()) if not unicodedata.combining(c))
    return unicodedata.normalize("NFC", re.sub(r"[\W_]", "", bare))

def stranger(candidate: dict, artist: str, hints: tuple[str, ...] = ()) -> bool:
    """Whether a record is clearly by someone else. Names in different scripts (周杰倫, Jay Chou) can't be
    compared, so they pass; so does a record whose artist the YouTube title names."""
    theirs = candidate.get("artistName") or ""
    if not name_key(theirs) or not name_key(artist):
        return False
    if any(re.search(rf"(?<!\w){re.escape(theirs.casefold())}(?!\w)", hint.casefold()) for hint in hints):
        return False
    comparable = False
    for a in variants(artist):
        for b in variants(theirs):
            x, y = name_key(a), name_key(b)
            if not x or not y or script(a) != script(b):
                continue
            comparable = True
            shared = set(re.findall(r"\w{2,}", a.casefold())) & set(re.findall(r"\w{2,}", b.casefold())) - FILLER
            # Simplified and traditional forms, or P!nk and Pink, differ by a character.
            if shared or x == y or difflib.SequenceMatcher(None, x, y).ratio() >= (0.75 if script(a) == "latin" else 0.6):
                return False
    return comparable

def fits(candidate: dict, duration: float, *, allow_plain: bool = False) -> bool:
    # Some LRCLIB records put untimed text in syncedLyrics; require real timestamps unless plainLyrics are allowed.
    # Music videos often run a few seconds longer than the album track; alignment re-times the lines.
    if allow_plain:
        if not (is_synced(candidate) or is_plain_only(candidate)):
            return False
    elif not is_synced(candidate):
        return False
    if duration <= 0:
        return True
    return abs(float(candidate.get("duration") or 0) - duration) <= 10

PROBE_TTL = 3600
PROBE_CACHE_MAX = 512
_probe_cache: dict[tuple[str, str, int], tuple[float, str]] = {}
_probe_rate_limited_until = 0.0
_probe_semaphores: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()

def _probe_key(artist: str, title: str, duration: float | None) -> tuple[str, str, int]:
    return (name_key(artist), name_key(title), round(float(duration or 0)))

def _probe_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _probe_semaphores.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(2)
        _probe_semaphores[loop] = sem
    return sem

def remember_probe(artist: str, title: str, duration: float | None, status: str) -> None:
    """Cache an authoritative lyrics availability status ('synced', 'plain', 'instrumental', 'none')."""
    if status not in ("synced", "plain", "instrumental", "none"):
        return
    key = _probe_key(artist, title, duration)
    now = time.monotonic()
    for old_key, (stamp, _) in list(_probe_cache.items()):
        if now - stamp > PROBE_TTL:
            _probe_cache.pop(old_key, None)
    while len(_probe_cache) >= PROBE_CACHE_MAX and key not in _probe_cache:
        oldest = min(_probe_cache, key=lambda k: _probe_cache[k][0])
        _probe_cache.pop(oldest, None)
    _probe_cache[key] = (now, status)

def _note_probe_limit(response) -> None:
    global _probe_rate_limited_until
    try:
        wait = max(1.0, min(60.0, math.ceil(float(response.headers.get("Retry-After")))))
    except (TypeError, ValueError, OverflowError, AttributeError):
        wait = 15.0
    _probe_rate_limited_until = max(_probe_rate_limited_until, time.monotonic() + wait)

def _classify_records(records: list[dict], artist: str, title: str, duration: float, hints: tuple[str, ...] = (), *, trust_artist: bool = False) -> str:
    matching_synced = matching_plain = matching_inst = False
    for c in records:
        if not isinstance(c, dict):
            continue
        if not trust_artist and artist and stranger(c, artist, hints):
            continue
        if duration > 0 and abs(float(c.get("duration") or 0) - duration) > 10:
            continue
        if is_synced(c):
            matching_synced = True
            break
        if is_plain_only(c):
            matching_plain = True
        elif c.get("instrumental"):
            matching_inst = True
    if matching_synced:
        return "synced"
    if matching_plain:
        return "plain"
    if matching_inst:
        return "instrumental"
    return "none"

async def probe(artist: str, title: str, duration: float | None = None, hints: tuple[str, ...] = ()) -> str:
    """Lightweight rate-limit-safe LRCLIB availability probe (at most 2 HTTP requests, cached)."""
    import httpx
    dur = float(duration or 0)
    key = _probe_key(artist, title, dur)
    now = time.monotonic()
    cached = _probe_cache.get(key)
    if cached and now - cached[0] <= PROBE_TTL:
        return cached[1]
    if now < _probe_rate_limited_until:
        return "unknown"
    if not title:
        return "none"
    sem = _probe_semaphore()
    async with sem:
        cached = _probe_cache.get(key)
        if cached and time.monotonic() - cached[0] <= PROBE_TTL:
            return cached[1]
        if time.monotonic() < _probe_rate_limited_until:
            return "unknown"
        try:
            async with lrclib() as client:
                if dur > 0 and artist:
                    response = await client.get("/api/get", params={"artist_name": artist, "track_name": title, "duration": round(dur)}, timeout=8.0)
                    if response.status_code in (429, 503):
                        _note_probe_limit(response)
                        return "unknown"
                    if response.status_code == 200:
                        status = _classify_records([response.json()], artist, title, dur, hints, trust_artist=True)
                        if status != "none":
                            remember_probe(artist, title, dur, status)
                            return status
                    elif response.status_code != 404:
                        return "unknown"
                params = {"artist_name": artist, "track_name": title} if artist else {"track_name": title}
                response = await client.get("/api/search", params=params, timeout=8.0)
                if response.status_code in (429, 503):
                    _note_probe_limit(response)
                    return "unknown"
                if response.status_code != 200:
                    return "unknown"
                records = response.json()
                status = _classify_records(records if isinstance(records, list) else [], artist, title, dur, hints)
                remember_probe(artist, title, dur, status)
                return status
        except (httpx.TransportError, ValueError):
            return "unknown"
        except Exception:
            return "unknown"

def lrclib():
    import httpx
    return httpx.AsyncClient(base_url="https://lrclib.net", timeout=20, headers={"User-Agent": "KTVibes/0.2 (home karaoke)"})

async def search(query: str, duration: float) -> list[dict]:
    """Free-text LRCLIB search for the remote, when the automatic lookup found nothing or the wrong song.
    Synced records beat unsynced plainLyrics; the closest in length to the song comes first."""
    async with lrclib() as client:
        response = await client.get("/api/search", params={"q": query})
        response.raise_for_status()
    usable = [c for c in response.json() if is_synced(c) or is_plain_only(c)]
    return sorted(usable, key=lambda c: (not is_synced(c), bool(c.get("instrumental")), abs(float(c.get("duration") or 0) - duration)))[:20]

async def record(record_id: int) -> dict | None:
    """One LRCLIB record by id, as listed by candidates() or search()."""
    async with lrclib() as client:
        response = await client.get(f"/api/get/{record_id}")
    if response.status_code != 404:  # gone is an answer; a rate limit or outage is for the caller to report
        response.raise_for_status()
    return response.json() if response.status_code == 200 else None

async def candidates(artist: str, title: str, duration: float, hints: tuple[str, ...] = (), exhaustive: bool = False, *, include_plain: bool = False) -> list[dict]:
    """LRCLIB records that fit the song. Stops at the first good one unless exhaustive (for the remote's picker)."""
    return (await lookup(artist, title, duration, hints, exhaustive, include_plain=include_plain))[0]

async def _lookup_with_meta(artist: str, title: str, duration: float, hints: tuple[str, ...] = (), exhaustive: bool = False, *, include_plain: bool = False) -> tuple[list[dict], bool, bool]:
    import httpx
    artists, titles = variants(artist), variants(title)
    want = wanted_script(artist, title, *hints)
    found, by_title = [], set()  # by_title: ids only the title search gave, which may be another artist's song
    # Without a language hint, a record with CJK lyrics still suggests romanized ones are a poor second.
    other = lambda c: c.get("id") in by_title and stranger(c, artist, hints)
    good = lambda c: fits(c, duration) and not other(c) and (native(c, want) if want else (native(c) or not any(map(native, found))))
    async with lrclib() as client:
        for attempt in range(3):  # as below: one slow answer shouldn't cost the song its lyrics
            try:
                response = await client.get("/api/get", params={"artist_name": artist, "track_name": title, "duration": round(duration)})
                break
            except httpx.TransportError:
                if attempt == 2:
                    raise
                await asyncio.sleep(1 + attempt)
        if response.status_code == 200:
            found.append(response.json())
        searches = [{"artist_name": a, "track_name": t} for a in artists for t in titles] + [{"q": f"{a} {t}"} for a in artists for t in titles] + [{"track_name": t} for t in titles]
        failure, limited = None, False
        for params in searches:
            # A song can have several LRCLIB records: romanized, or another language's version.
            # Keep looking until a synced one in the song's own script turns up, or LRCLIB asks us to slow down.
            if limited or not exhaustive and any(map(good, found)):
                break
            # LRCLIB intermittently returns 5xx; retry, then move on to the next variant.
            for attempt in range(3):
                try:
                    response = await client.get("/api/search", params=params)
                    response.raise_for_status()
                    records = response.json()
                    if "artist_name" not in params and "q" not in params:
                        by_title |= {c.get("id") for c in records} - {c.get("id") for c in found}
                    found += records
                    break
                except (httpx.TransportError, httpx.HTTPStatusError) as error:
                    failure = error
                    status = error.response.status_code if isinstance(error, httpx.HTTPStatusError) else None
                    limited = status == 429
                    if status and status < 500:
                        break
                    await asyncio.sleep(1 + attempt)
        # The picker shows every version, so a cut-short list would mislead; the automatic lookup uses what it has.
        if failure and (not found or limited and exhaustive):
            raise failure
    synced_unique = {c.get("id") or id(c): c for c in found if fits(c, duration)}
    if include_plain:
        plain_unique = {c.get("id") or id(c): c for c in found if fits(c, duration, allow_plain=True) and is_plain_only(c)}
        unique = {**plain_unique, **synced_unique} if exhaustive else (synced_unique or plain_unique)
    else:
        unique = synced_unique
    if not exhaustive:  # the picker still offers them, last, for someone to judge
        unique = {key: c for key, c in unique.items() if not other(c)}
    has_instrumental = False
    if not unique:
        for c in found:
            if not c.get("instrumental"):
                continue
            if duration > 0 and abs(float(c.get("duration") or 0) - duration) > 10:
                continue
            if not other(c):
                has_instrumental = True
                break
    if not want:
        # Latin-only names (say "NewJeans - Super Shy"): the original language usually has the most records;
        # translations and other-language releases fewer. Ties favour Korean, then Chinese.
        votes = [script(record_text(c)) for c in unique.values()]
        votes = [v for v in votes if v != "latin"]
        want = max(("ko", "zh", "ja"), key=votes.count) if votes else None
    return sorted(unique.values(), key=lambda c: (other(c), *rank(c, titles, duration, want))), limited, has_instrumental

async def lookup(artist: str, title: str, duration: float, hints: tuple[str, ...] = (), exhaustive: bool = False, *, include_plain: bool = False) -> tuple[list[dict], bool]:
    """candidates(), and whether LRCLIB cut the search short (its 429), so what was found may lack the song's own version."""
    matches, limited, _ = await _lookup_with_meta(artist, title, duration, hints, exhaustive, include_plain=include_plain)
    return matches, limited

async def fetch(artist: str, title: str, duration: float, hints: tuple[str, ...] = ()) -> dict:
    """The best record's lyrics (falling back to plainLyrics status when no synced record exists).
    `partial`: LRCLIB cut the search short, so look again next time."""
    matches, partial, has_instrumental = await _lookup_with_meta(artist, title, duration, hints, include_plain=True)
    if matches and is_synced(matches[0]):
        raw = matches[0].get("syncedLyrics", "")
        status, plain, record_id = "synced", "", matches[0].get("id")
    elif matches and is_plain_only(matches[0]):
        raw = ""
        status, plain, record_id = "plain", matches[0].get("plainLyrics", "") or "", matches[0].get("id")
    elif has_instrumental:
        raw, status, plain, record_id = "", "instrumental", "", None
    else:
        raw, status, plain, record_id = "", "none", "", None
    if not partial:
        remember_probe(artist, title, duration, status)
    return {"raw": raw, "lines": parse_lrc(raw), "partial": partial, "status": status, "plain": plain, "record_id": record_id}

if __name__ == "__main__":
    print(json.dumps(asyncio.run(fetch(sys.argv[1], sys.argv[2], float(sys.argv[3]))), ensure_ascii=False, indent=2))
