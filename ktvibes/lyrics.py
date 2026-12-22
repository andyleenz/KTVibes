"""Unicode LRC support. Run: uv run python -m ktvibes.lyrics ARTIST TITLE SECONDS"""
import asyncio
import difflib
import functools
import itertools
import json
import re
import sys
import unicodedata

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

def follow_drift(lines: list[dict], found: dict[int, tuple[float, float]], energy, hop: float = 0.05) -> list[float]:
    """Seconds to move each line by, from where a match against the whole song `found` it: {line: (start, score)}.

    Verses match well, but a layered chorus scores low wherever it is put, right or wrong (BIGBANG's Lies),
    so only good matches that agree with a neighbour count, and the lines between follow them."""
    import numpy as np
    none = [0.0] * len(lines)
    stamps = np.array([line["t"] for line in lines], dtype=float)
    energy = np.asarray(energy)
    if not len(energy) or not found:
        return none
    sung = (energy > np.percentile(energy, 95) * 0.15).astype(float)

    def heard(index, offset):
        """How much of a line is singing if it moves by `offset`."""
        start = stamps[index] + offset
        part = sung[max(0, int(start / hop)): int((start + line_end(lines, index) - stamps[index]) / hop)]
        return float(part.mean()) if len(part) and start >= 0 else 0.0

    order = sorted(found)
    offset = {index: found[index][0] - stamps[index] for index in order}
    good = [index for index in order if found[index][1] >= 0.35]
    good = [index for k, index in enumerate(good)
            if any(abs(offset[index] - offset[other]) <= 1.5 for other in good[max(0, k - 1):k] + good[k + 1:k + 2])]
    if len(good) < 4:
        return none
    anchors = {index: float(np.median([offset[other] for other in good[max(0, k - 1):k + 2]])) for k, index in enumerate(good)}

    def between(anchors):
        """Offsets for every line: a small change is spread over the lines between two anchors, a cut or an
        added break happens at one line, the one that leaves the most singing under the lyrics."""
        known = sorted(anchors)
        out = np.interp(stamps, stamps[known], [anchors[index] for index in known])
        for left, right in zip(known, known[1:]):
            a, b = anchors[left], anchors[right]
            if abs(b - a) > 4:
                inside = [index for index in range(left + 1, right) if lines[index]["text"]]
                fits = [sum(heard(index, a) for index in inside[:k]) + sum(heard(index, b) for index in inside[k:])
                        for k in range(len(inside) + 1)]
                cut = (inside + [right])[max(range(len(fits)), key=lambda k: (round(fits[k], 1), k))]
                out[left + 1:cut], out[cut:right] = a, b
        return out

    out = between(anchors)
    # An added break before a last chorus has no good match after it. Five lines in a row that agree on where
    # they went are believed only if singing is missing where they are now and there where they would go.
    k = 0
    while k < len(order):
        end = k + 1
        while end < len(order) and np.ptp([offset[index] for index in order[k:end + 1]]) <= 1.5:
            end += 1
        group = order[k:end]
        shift = float(np.median([offset[index] for index in group]))
        now = np.mean([heard(index, out[index]) for index in group])
        if len(group) >= 5 and not set(group) & set(anchors) and np.mean([heard(index, shift) for index in group]) >= max(0.8, now + 0.2):
            anchors.update(dict.fromkeys(group, shift))
            k = end
        else:
            k += 1
    out = between(anchors)
    if np.abs(out).max() < 0.5:
        return none  # Small offsets are left to per-line alignment.
    moved = np.maximum.accumulate(stamps + out)
    # The empty stamp that closes the lyrics may land past the end of the audio; a sung line may not.
    if moved[order[-1]] >= len(energy) * hop or moved[0] < 0:
        return none
    return [round(float(value), 2) for value in moved - stamps]

def shift_lines(lines: list[dict], shift: float) -> list[dict]:
    for line in lines:
        line["t"] = round(max(0.0, line["t"] + shift), 2)
        for unit in line.get("units") or []:
            unit[1], unit[2] = round(max(0.0, unit[1] + shift), 2), round(max(0.0, unit[2] + shift), 2)
    return lines

ECHO = re.compile(r"^\s*[(（][^()（）]*[)）]\s*$")

def echo(line: dict) -> bool:
    """A line wholly in brackets is a backing vocal ("(Caught in the undertow)"), often sung over the lead line."""
    return bool(ECHO.match(line.get("text") or ""))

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
        start = min(max(first - lead if units else first, 0 if backing else previous_end), first)
        line["start"] = previous_start = round(max(start, previous_start), 2)
        line.pop("over", None)
        if backing and lead_index is not None:
            line["over"] = lead_index
        elif not backing:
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
        # Energy can't tell a backing vocal from the lead, so this estimate stops at any next line.
        end = min(lines[index + 1]["t"] if index + 1 < len(lines) else line["t"] + 8, line["t"] + 15)
        # LRC stamps often come before the previous line is finished: start after its last aligned word.
        previous = lines[index - 1].get("units") if index and not echo(line) else None
        start = min(max(line["t"], previous[-1][2] if previous else 0), end - 0.5) if end - line["t"] > 0.5 else line["t"]
        window = energy[int(start / hop): max(int(start / hop) + 1, int(end / hop))]
        active = window > max(floor, float(np.percentile(window, 90)) * 0.25) if len(window) else window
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
        line["units"] = [[unit, at(weights[i], "right") if i else start, at(weights[i + 1], "left")] for i, unit in enumerate(units)]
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
    found = script(candidate.get("syncedLyrics") or "")
    return found == want if want else found != "latin"

VERSION = re.compile(r"\b(?:re-?mix|live|acoustic|sped up|slowed|cover|demo|instrumental|inst|karaoke)\b", re.I)

LIVE_ALBUM = re.compile(r"\b(?:concert|tour|live (?:at|in|from|cd|album))\b|콘서트", re.I)

def rank(candidate: dict, titles: list[str], duration: float, want: str | None = None) -> tuple:
    track = candidate.get("trackName", "").casefold()
    live = LIVE_ALBUM.search(candidate.get("albumName") or "") is not None
    asked = {word.casefold() for t in titles for word in VERSION.findall(t)}
    # A remix or live take can be nearer in length than the song itself, but its times are its own.
    return (not any(t.casefold() in track for t in titles), bool({word.casefold() for word in VERSION.findall(track)} - asked) or live, want is not None and not native(candidate, want),
            abs(float(candidate["duration"]) - duration))

FILLER = {"the", "and", "feat", "ft", "dj", "mc"}

def name_key(name: str) -> str:
    """A name for loose comparison: no case, accents, spaces or punctuation."""
    bare = "".join(c for c in unicodedata.normalize("NFKD", name.casefold()) if not unicodedata.combining(c))
    return unicodedata.normalize("NFC", re.sub(r"[\W_]", "", bare))

def by_artist(candidate: dict, artist: str, hints: tuple[str, ...] = ()) -> bool | None:
    """Whether a record is by this artist, or one the YouTube title names. None when there is no telling:
    names in different scripts (周杰倫, Jay Chou) can't be compared."""
    theirs = candidate.get("artistName") or ""
    if not name_key(theirs) or not name_key(artist):
        return None
    if any(re.search(rf"(?<!\w){re.escape(theirs.casefold())}(?!\w)", hint.casefold()) for hint in hints):
        return True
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
                return True
    return False if comparable else None

def other_title(candidate: dict, titles: list[str]) -> bool:
    """Whether a record is clearly another song, as a search on artist and title words can return: BIGBANG's
    Last Dance for their Lies. Names in different scripts can't be compared, so they pass."""
    track = candidate.get("trackName") or ""
    comparable = False
    for a in titles:
        for b in variants(track):
            x, y = name_key(a), name_key(b)
            if not x or not y or script(a) != script(b):
                continue
            comparable = True
            short, long = sorted((x, y), key=len)
            # A short name inside a longer one is chance ("I" in "Rain") unless it stands as a word there.
            inside = short in long and (len(short) >= 4 or script(a) != "latin" and len(short) >= 2)
            if inside or re.search(rf"(?<!\w){re.escape(a.casefold())}(?!\w)", b.casefold()) or difflib.SequenceMatcher(None, x, y).ratio() >= 0.7:
                return False
    return comparable

def fits(candidate: dict, duration: float) -> bool:
    # Some LRCLIB records put untimed text in syncedLyrics; require real timestamps.
    # Music videos often run a few seconds longer than the album track; alignment re-times the lines.
    return bool(STAMP.search(candidate.get("syncedLyrics") or "")) and abs(float(candidate.get("duration") or 0) - duration) <= 10

def album_cut(candidate: dict, duration: float) -> bool:
    """Lyrics of the album track, for a video longer than it: find_shift and the aligner's second look
    follow the intro and breaks a video adds, so these beat having none. Under three quarters of
    the video's length, too much of it would go without lyrics, or the record is only a clip."""
    return bool(STAMP.search(candidate.get("syncedLyrics") or "")) and 0.75 * duration <= float(candidate.get("duration") or 0) <= duration

def lrclib():
    import httpx
    return httpx.AsyncClient(base_url="https://lrclib.net", timeout=20, headers={"User-Agent": "KTVibes/0.2 (home karaoke)"})

async def search(query: str, duration: float) -> list[dict]:
    """Free-text LRCLIB search for the remote, when the automatic lookup found nothing or the wrong song.
    Any synced record qualifies; the closest in length to the song comes first."""
    async with lrclib() as client:
        response = await client.get("/api/search", params={"q": query})
        response.raise_for_status()
    synced = [c for c in response.json() if STAMP.search(c.get("syncedLyrics") or "")]
    return sorted(synced, key=lambda c: abs(float(c.get("duration") or 0) - duration))[:20]

async def record(record_id: int) -> dict | None:
    """One LRCLIB record by id, as listed by candidates() or search()."""
    async with lrclib() as client:
        response = await client.get(f"/api/get/{record_id}")
    if response.status_code != 404:  # gone is an answer; a rate limit or outage is for the caller to report
        response.raise_for_status()
    return response.json() if response.status_code == 200 else None

async def candidates(artist: str, title: str, duration: float, hints: tuple[str, ...] = (), exhaustive: bool = False) -> list[dict]:
    """LRCLIB records that fit the song. Stops at the first good one unless exhaustive (for the remote's picker)."""
    return (await lookup(artist, title, duration, hints, exhaustive))[0]

async def lookup(artist: str, title: str, duration: float, hints: tuple[str, ...] = (), exhaustive: bool = False) -> tuple[list[dict], bool]:
    """candidates(), and whether LRCLIB cut the search short (its 429), so what was found may lack the song's own version."""
    import httpx
    artists = variants(artist)
    titles = [name for name in variants(title) if not re.match(r"(?:feat|ft|with|prod)\b", name, re.I)] or [title]
    want = wanted_script(artist, title, *hints)
    found, by_title = [], set()  # by_title: ids only the title search gave, which may be another artist's song
    # Without a language hint, a record with CJK lyrics still suggests romanized ones are a poor second.
    other = lambda c: other_title(c, titles) or c.get("id") in by_title and by_artist(c, artist, hints) is False
    good = lambda c: fits(c, duration) and not other(c) and not rank(c, titles, duration)[1] and (native(c, want) if want else (native(c) or not any(map(native, found))))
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
            # Keep looking until one in the song's own script turns up, or LRCLIB asks us to slow down.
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
    unique = {c.get("id") or id(c): c for c in found if fits(c, duration) or album_cut(c, duration) and by_artist(c, artist, hints)}
    if not exhaustive:  # the picker still offers them, last, for someone to judge
        unique = {key: c for key, c in unique.items() if not other(c)}
    if not want:
        # Latin-only names (say "NewJeans - Super Shy"): the original language usually has the most records;
        # translations and other-language releases fewer. Ties favour Korean, then Chinese.
        votes = [script(c.get("syncedLyrics") or "") for c in unique.values()]
        votes = [v for v in votes if v != "latin"]
        want = max(("ko", "zh", "ja"), key=votes.count) if votes else None
    def order(candidate):
        *match, length = rank(candidate, titles, duration, want)
        if not (fitting := fits(candidate, duration)):
            # Nearest the video is no guide to an album cut: a concert take filed under a best-of is longer
            # than the song. The length most records share is the song's.
            length = -sum(abs(float(c["duration"]) - float(candidate["duration"])) <= 2 for c in unique.values()
                          if not rank(c, titles, duration, want)[1])
        return (other(candidate), *match, not fitting, length)
    return sorted(unique.values(), key=order), limited

async def fetch(artist: str, title: str, duration: float, hints: tuple[str, ...] = ()) -> dict:
    """The best record's lyrics. `partial`: LRCLIB cut the search short, so look again next time."""
    matches, partial = await lookup(artist, title, duration, hints)
    raw = matches[0].get("syncedLyrics", "") if matches else ""
    return {"raw": raw, "lines": parse_lrc(raw), "partial": partial}

if __name__ == "__main__":
    print(json.dumps(asyncio.run(fetch(sys.argv[1], sys.argv[2], float(sys.argv[3]))), ensure_ascii=False, indent=2))
