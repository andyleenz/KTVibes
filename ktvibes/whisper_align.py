"""Per-word/character lyric timing by forced alignment using Whisper (via stable-ts).

Uses Whisper ``large-v3-turbo`` by default on CUDA/ROCm GPUs with at least 4 GiB VRAM.
Falls back automatically to ``ktvibes.align._align_mms`` on CPUs, low-VRAM GPUs,
unsupported accelerators, or when ``stable-ts`` is not installed.
"""
import importlib.util
import logging
import math
import os
import re
import threading
from pathlib import Path

from . import lyrics

log = logging.getLogger(__name__)

MIN_VRAM_BYTES = 4 * 1024**3
MIN_PROB = 0.15
WHISPER_LEAD = 0.05
DEFAULT_MODEL = "turbo"
CPU_DEFAULT_MODEL = "small"
SAMPLE_RATE = 16000

_HALLUCINATION_RE = re.compile(
    r"^(?:thank(?:s|\s+you)\s+(?:so\s+much\s+)?for\s+watching[.!♪\s]*"
    r"|please\s+(?:like\s+and\s+)?subscribe[.!♪\s]*"
    r"|subtitles?\s+by\b.*"
    r"|transcribed\s+by\b.*"
    r"|amara\.org.*"
    r"|mbc\s*뉴스.*"
    r"|시청해\s*주셔서\s*감사합니다[.!♪\s]*"
    r"|구독과\s*좋아요.*"
    r"|ご視聴ありがとうございました[.!♪\s]*"
    r"|チャンネル登録.*"
    r"|[\[(（]\s*(?:music|instrumental|applause|laughter|singing|음악|音楽|音乐|музыка)\s*[\])）]"
    r"|(?:динамичная|спокойная|грустная|весёлая|веселая|тревожная|напряжённая|напряженная)\s+музыка[.!♪\s]*"
    r"|музыка[.!♪\s]*"
    r"|[♪♫\s.!?,-]+)$",
    re.I,
)

# Non-Latin language codes ignored when script() already classified lyrics as Latin.
_NON_LATIN_LANGS = {
    "zh", "ja", "ko", "ar", "he", "ru", "uk", "el", "th", "hi", "bn", "ta", "te",
    "ml", "kn", "gu", "pa", "ur", "fa", "ka", "hy", "am", "my", "km", "lo",
}

_lock = threading.Lock()
_model = None
_loaded_key = None
_warmed_key = None


def _select_device() -> str:
    """Pick the compute device, reusing ktvibes.device.select() when available."""
    try:
        from . import device as compute_device
        return compute_device.select()
    except ImportError:
        pass
    override = os.environ.get("KTVIBES_DEVICE", "").strip()
    if override:
        return override
    import torch
    if torch.cuda.is_available():
        count = torch.cuda.device_count()
        if count <= 1:
            return "cuda:0" if count == 1 else "cuda"

        def rank(index: int) -> tuple[int, int]:
            props = torch.cuda.get_device_properties(index)
            integrated = getattr(props, "is_integrated", 0)
            return (0 if integrated else 1, getattr(props, "total_memory", 0))

        return f"cuda:{max(range(count), key=rank)}"
    if hasattr(torch, "xpu") and torch.xpu.is_available():
        return "xpu"
    if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def _describe_device(device_str: str) -> str:
    try:
        from . import device as compute_device
        return compute_device.describe(device_str)
    except ImportError:
        return device_str


def is_available() -> bool:
    """Return True when stable-ts is importable in the current environment."""
    return importlib.util.find_spec("stable_whisper") is not None


def should_use_auto(device_str: str | None = None) -> bool:
    """Return True when auto mode should pick Whisper over MMS_FA."""
    if not is_available():
        return False
    import torch
    dev = _select_device() if device_str is None else device_str
    if not dev.startswith("cuda") or not torch.cuda.is_available():
        return False
    index = int(dev.split(":", 1)[1]) if ":" in dev else 0
    try:
        props = torch.cuda.get_device_properties(index)
        return getattr(props, "total_memory", 0) >= MIN_VRAM_BYTES
    except Exception:
        return False


def can_transcribe(device_str: str | None = None) -> bool:
    """Return True whenever Whisper vocal transcription can run (auto on fast GPUs, manual button on CPU/low-VRAM)."""
    return is_available()


def should_auto_transcribe(device_str: str | None = None) -> bool:
    """Return True when hardware is fast enough to auto-transcribe missing lyrics during song prep."""
    if not is_available():
        return False
    override = os.environ.get("KTVIBES_AUTO_TRANSCRIBE", "").strip().lower()
    if override in ("0", "false", "off", "no"):
        return False
    if override in ("1", "true", "on", "yes"):
        return True
    return should_use_auto(device_str)


def model_name(device_str: str | None = None) -> str:
    custom = os.environ.get("KTVIBES_WHISPER_MODEL", "").strip()
    if custom:
        return custom
    dev = _select_device() if device_str is None else device_str.strip().lower()
    return DEFAULT_MODEL if should_use_auto(dev) else CPU_DEFAULT_MODEL


def model_cache_dir() -> str:
    custom = os.environ.get("KTVIBES_WHISPER_CACHE", "").strip()
    if custom:
        return custom
    torch_home = os.environ.get("TORCH_HOME", "").strip()
    if torch_home:
        return str(Path(torch_home) / "whisper")
    return str(Path.home() / ".cache" / "whisper")


def _load():
    global _model, _loaded_key
    dev = _select_device()
    name = model_name(dev)
    cache = model_cache_dir()
    key = (name, dev, cache)
    if _model is None or _loaded_key != key:
        import stable_whisper
        Path(cache).mkdir(parents=True, exist_ok=True)
        _model = stable_whisper.load_model(name, device=dev, download_root=cache)
        _loaded_key = key
        log.info("Whisper alignment model (%s) loaded on %s", name, _describe_device(dev))
    return _model


def warm():
    """Load the Whisper model ahead of the first song and warm GPU kernels once."""
    global _warmed_key
    with _lock:
        model = _load()
        if _warmed_key == _loaded_key:
            return
        try:
            import numpy as np
            import torch
            import whisper

            if not str(getattr(model, "device", "")).startswith("cuda"):
                _warmed_key = _loaded_key
                return
            dummy = np.zeros(SAMPLE_RATE, dtype=np.float32)
            padded = whisper.pad_or_trim(dummy)
            n_mels = getattr(getattr(model, "dims", None), "n_mels", 80)
            mel = whisper.log_mel_spectrogram(padded, n_mels=n_mels).to(model.device)
            with torch.inference_mode():
                features = model.embed_audio(mel.unsqueeze(0))
                tokens = torch.tensor([[50258]], dtype=torch.long, device=model.device)
                model.logits(tokens, features)
            _warmed_key = _loaded_key
        except Exception:
            log.debug("Whisper kernel warmup skipped", exc_info=True)


def _local_drift(drifts: dict[int, float], index: int, limit: int = 5) -> float:
    """Median (aligned_start - lrc_t) of the nearest aligned lines around ``index``."""
    if not drifts:
        return 0.0
    nearest = sorted((abs(k - index), d) for k, d in drifts.items())[:limit]
    values = sorted(d for _, d in nearest)
    return values[len(values) // 2]


def _trim_leading_silence(
    audio_16k,
    rate: int = SAMPLE_RATE,
    margin: float = 1.5,
    hop: float = 0.05,
    first_lrc_t: float | None = None,
):
    """Trim silent MV intros before feeding audio to Whisper, returning (trimmed, offset_seconds).

    When ``first_lrc_t`` sits on active singing separated from an earlier brief vocal (e.g. a spoken
    MV intro) by >= 1.0 s of silence, anchor the trim to ``first_lrc_t`` instead.
    """
    import numpy as np
    audio = np.asarray(audio_16k, dtype=np.float32)
    energy = lyrics.envelope(audio, rate, hop=hop)
    if not len(energy):
        return audio, 0.0
    peak = float(np.percentile(energy, 95))
    if peak <= 0:
        return audio, 0.0
    # Detect gentle opening verses with a lower threshold so quiet intros aren't trimmed away,
    # while keeping 0.15 * peak for sustained singing checks after spoken MV intros.
    soft_active = energy > peak * 0.04
    loud_active = energy > peak * 0.15
    run = max(1, int(round(0.25 / hop)))
    csum = np.concatenate([[0], np.cumsum(soft_active.astype(np.int32))])
    hits = np.flatnonzero((csum[run:] - csum[:-run]) >= run)
    if not len(hits):
        return audio, 0.0
    first_vocal_s = int(hits[0]) * hop
    anchor_s = first_vocal_s
    if first_lrc_t is not None:
        if first_vocal_s > first_lrc_t - 0.5:
            w0 = max(0, int(round((first_lrc_t - 0.5) / hop)))
            w1 = min(len(soft_active), int(round((first_lrc_t + 4.0) / hop)))
            if w1 > w0 and float(soft_active[w0:w1].mean()) >= 0.15:
                anchor_s = min(anchor_s, first_lrc_t)
        elif (first_lrc_t - first_vocal_s) >= 4.0:
            gap_run = max(1, int(round(1.0 / hop)))
            lo = int(round(first_vocal_s / hop))
            hi = min(len(loud_active), int(round(first_lrc_t / hop)))
            has_gap = False
            if hi - lo >= gap_run:
                silent = (~loud_active[lo:hi]).astype(np.int32)
                sc = np.concatenate([[0], np.cumsum(silent)])
                has_gap = bool(np.any((sc[gap_run:] - sc[:-gap_run]) >= gap_run))
            a0 = max(0, int(round((first_lrc_t - 0.5) / hop)))
            a1 = min(len(loud_active), int(round((first_lrc_t + 2.0) / hop)))
            lrc_active = a1 > a0 and float(loud_active[a0:a1].mean()) >= 0.25
            if has_gap and lrc_active:
                anchor_s = first_lrc_t
    offset_s = max(0.0, anchor_s - margin)
    if offset_s < 2.0:
        return audio, 0.0
    start_sample = min(len(audio), int(round(offset_s * rate)))
    return np.ascontiguousarray(audio[start_sample:], dtype=np.float32), round(start_sample / rate, 3)


def _word_weight(text: str) -> int:
    return max(1, sum(lyrics.weight(u) for u in lyrics.split_units(text)))


def _redistribute_collapsed(words: list[tuple[str, float, float, float]]) -> list[tuple[str, float, float, float]]:
    """Split time from adjacent donor words across collapsed (<0.04 s) word runs."""
    out = list(words)
    n = len(out)
    if n < 2:
        return out
    i = 0
    while i < n:
        if (out[i][2] - out[i][1]) >= 0.04:
            i += 1
            continue
        j = i
        while j + 1 < n and (out[j + 1][2] - out[j + 1][1]) < 0.04:
            j += 1
        left_ok = i > 0 and (out[i][1] - out[i - 1][2]) <= 0.05 and (out[i - 1][2] - out[i - 1][1]) >= 0.04
        right_ok = j + 1 < n and (out[j + 1][1] - out[j][2]) <= 0.05 and (out[j + 1][2] - out[j + 1][1]) >= 0.04
        if not left_ok and not right_ok:
            i = j + 1
            continue
        left_dur = (out[i - 1][2] - out[i - 1][1]) if left_ok else -1.0
        right_dur = (out[j + 1][2] - out[j + 1][1]) if right_ok else -1.0
        if left_ok and right_ok:
            if (left_dur >= 0.25) != (right_dur >= 0.25):
                use_left = left_dur >= 0.25
            else:
                use_left = left_dur >= right_dur
        else:
            use_left = left_ok
        lo, hi = (i - 1, j) if use_left else (i, j + 1)
        c_start, c_end = out[lo][1], out[hi][2]
        span = c_end - c_start
        if span > 0:
            weights = [_word_weight(out[k][0]) for k in range(lo, hi + 1)]
            total_w = sum(weights)
            acc = 0.0
            for offset, w in enumerate(weights):
                k = lo + offset
                a = c_start + span * (acc / total_w)
                acc += w
                b = c_start + span * (acc / total_w)
                out[k] = (out[k][0], a, max(a, b), out[k][3])
        i = hi + 1
    return out


def _clean_words(words, offset_s: float = 0.0) -> list[tuple[str, float, float, float]]:
    """Normalize word objects/tuples, drop non-finite entries, snap isolated low-prob edge outliers,
    and redistribute collapsed (<0.04 s) word runs across adjacent donor words."""
    out: list[tuple[str, float, float, float]] = []
    for w in words or []:
        if isinstance(w, tuple):
            text, st, en, pr = w
        else:
            text, st, en, pr = w.word, w.start, w.end, w.probability
        if st is None or en is None or pr is None:
            continue
        st_f, en_f, pr_f = float(st) + offset_s, float(en) + offset_s, float(pr)
        if not (math.isfinite(st_f) and math.isfinite(en_f) and math.isfinite(pr_f)):
            continue
        if en_f < st_f:
            en_f = st_f
        out.append((str(text), st_f, en_f, pr_f))
    if len(out) >= 2:
        w0, s0, e0, p0 = out[0]
        _, s1, _, _ = out[1]
        if p0 < 0.15 and (s1 - e0) > 1.5:
            ns = max(0.0, s1 - 0.2)
            out[0] = (w0, ns, max(ns, s1), p0)
        wl, sl, el, pl = out[-1]
        _, _, ep, _ = out[-2]
        if pl < 0.15 and (sl - ep) > 1.5:
            out[-1] = (wl, ep, ep + 0.2, pl)
    return _redistribute_collapsed(out)


def _rms_envelope(audio_16k, rate: int = SAMPLE_RATE, hop_s: float = 0.02):
    """Return (rms_frames, silence_threshold) at ``hop_s`` resolution on separated vocals."""
    import numpy as np
    audio = np.asarray(audio_16k, dtype=np.float32)
    hop = max(1, int(round(rate * hop_s)))
    n_frames = len(audio) // hop
    if n_frames <= 0:
        return np.zeros(0, dtype=np.float32), 0.0
    frames = audio[:n_frames * hop].reshape(n_frames, hop)
    rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    p95 = float(np.percentile(rms, 95))
    if p95 <= 1e-5:
        return rms, 0.0
    return rms, max(0.004, p95 * 0.06)


def _tighten_segment_words(
    words: list[tuple[str, float, float, float]],
    rms,
    thr: float,
    lrc_t: float,
    local_drift: float = 0.0,
    prev_is_echo: bool = False,
    hop_s: float = 0.02,
) -> list[tuple[str, float, float, float]]:
    """Clamp inter-line gap dumps on word[0] and trim silent vocal margins using RMS energy."""
    import numpy as np
    out = list(words)
    if not out:
        return out

    # 1. Acoustic vocal-onset/offset tightening against separated-vocal RMS envelope.
    if len(rms) > 0 and thr > 0:
        n_frames = len(rms)
        gap_frames = max(1, int(round(0.30 / hop_s)))
        for idx, (w_text, s, e, p) in enumerate(out):
            if e - s < 0.25:
                continue
            f0 = max(0, min(n_frames - 1, int(s / hop_s)))
            f1 = max(f0 + 1, min(n_frames, int(math.ceil(e / hop_s))))
            seg = rms[f0:f1]
            act = np.flatnonzero(seg >= thr)
            if not len(act):
                continue

            # Internal silent-valley check (word 0 after a previous line, or single-unit mid-line word).
            check_valley = (e - s) >= 1.0 and (
                (idx == 0 and len(out) >= 2 and (out[1][1] - e) <= 0.15)
                or (idx > 0 and len(lyrics.split_units(w_text.strip())) == 1)
            )
            if check_valley:
                last_act = int(act[-1])
                if last_act >= gap_frames:
                    silent = (seg[:last_act] < thr).astype(np.int32)
                    sc = np.concatenate([[0], np.cumsum(silent)])
                    runs = np.flatnonzero((sc[gap_frames:] - sc[:-gap_frames]) >= gap_frames)
                    if len(runs):
                        r0 = int(runs[-1])
                        g_start = r0
                        while g_start > 0 and seg[g_start - 1] < thr:
                            g_start -= 1
                        gap_end = r0 + gap_frames
                        after = np.flatnonzero(seg[gap_end:last_act + 1] >= thr)
                        if len(after):
                            last_gap_end = gap_end + int(after[0])
                            pre_act = float((seg[:g_start] >= thr).sum()) * hop_s
                            post_act = float((seg[last_gap_end:] >= thr).sum()) * hop_s
                            allow_advance = idx == 0 or (
                                pre_act <= 0.35
                                and post_act >= 0.25
                                and float(seg[last_gap_end:].max()) >= float(seg[:max(1, g_start)].max()) * 0.8
                            )
                            if allow_advance:
                                s = min(e - 0.14, s + last_gap_end * hop_s - 0.03)
                                f0 = max(0, min(n_frames - 1, int(s / hop_s)))
                                seg = rms[f0:f1]
                                act = np.flatnonzero(seg >= thr)
                                if not len(act):
                                    out[idx] = (w_text, s, e, p)
                                    continue

            # Leading silence trim.
            lead_sil = int(act[0]) * hop_s
            prev_end = out[idx - 1][2] if idx > 0 else -1.0
            min_lead = 0.12 if idx == 0 else 0.18
            if lead_sil >= min_lead and (idx == 0 or (s - prev_end) >= 0.08):
                s = min(e - 0.14, s + lead_sil - 0.03)

            # Trailing silence trim.
            if e - s >= 0.35:
                f0 = max(0, min(n_frames - 1, int(s / hop_s)))
                seg = rms[f0:f1]
                off_thr = max(thr, float(np.percentile(seg, 90)) * 0.12) if (e - s) >= 1.2 else thr
                act_end = np.flatnonzero(seg >= off_thr)
                next_start = out[idx + 1][1] if idx + 1 < len(out) else 1e9
                if len(act_end):
                    trail_sil = (len(seg) - 1 - int(act_end[-1])) * hop_s
                    if trail_sil >= 0.30 and (idx == len(out) - 1 or (next_start - e) >= 0.08):
                        e = max(s + 0.14, e - trail_sil + 0.08)

            out[idx] = (w_text, s, e, p)

    # 2. Inter-line gap-dump clamp on out[0] when backing vocals/bleed bridged the gap.
    if len(out) >= 2:
        w0, s0, e0, p0 = out[0]
        _, s1, _, _ = out[1]
        _, _, el, _ = out[-1]
        dur0 = e0 - s0
        if (s1 - e0) <= 0.15 and dur0 > 0.9:
            rest_w = max(1, sum(_word_weight(w[0]) for w in out[1:]))
            spw = max(0.2, el - s1) / rest_w
            w0_w = _word_weight(w0)
            max_dur0 = max(0.95, min(1.8, w0_w * max(0.42, spw * 2.5)))
            expected_t = lrc_t + local_drift
            if dur0 > max_dur0 and (
                p0 < 0.65
                or s0 < expected_t - 0.7
                or prev_is_echo
                or dur0 > max(1.8, max_dur0 * 1.4)
            ):
                nat_dur0 = min(1.1, max(0.28, w0_w * min(0.45, max(0.22, spw * 1.3))))
                s0 = max(s0, e0 - nat_dur0)
                out[0] = (w0, s0, e0, p0)

    return out


def _extend_sustained_line_ends(
    lines: list[dict],
    aligned: set[int],
    rms,
    thr: float,
    duration: float,
    hop_s: float = 0.02,
) -> None:
    """Extend a line's last sung unit across a continuous held note (e.g. belted climax endings)."""
    import numpy as np
    if not aligned or len(rms) == 0 or thr <= 0:
        return
    n_f = len(rms)
    for li in sorted(aligned):
        ln = lines[li]
        us = ln.get("units")
        if not us or (lyrics.echo(ln) and not lyrics.is_standalone_echo(lines, li)):
            continue
        ui = next((k for k in range(len(us) - 1, -1, -1) if str(us[k][0]).strip()), None)
        if ui is None:
            continue
        ws, we = float(us[ui][1]), float(us[ui][2])
        ceil_t = duration
        for nxt in range(li + 1, len(lines)):
            if not lines[nxt].get("text"):
                continue
            nt = float(lines[nxt]["units"][0][1]) if lines[nxt].get("units") else float(lines[nxt]["t"])
            ceil_t = nt - 0.12
            break
        max_e = min(ceil_t, we + 6.0)
        if max_e <= we + 0.40:
            continue
        f_ws = max(0, min(n_f - 1, int(ws / hop_s)))
        f_we = max(f_ws + 1, min(n_f, int(round((we + WHISPER_LEAD) / hop_s))))
        w_seg = rms[f_ws:f_we]
        f_p0, f_p1 = max(0, f_we - 5), min(n_f, f_we + 4)
        ref = max(
            float(np.percentile(w_seg, 75)) if len(w_seg) else 0.0,
            float(np.median(rms[f_p0:f_p1])) if f_p1 > f_p0 else 0.0,
        )
        if ref < thr * 2.5:
            continue
        sus_thr = max(thr * 2.5, ref * 0.40)
        if float(rms[max(0, f_we - 1):min(n_f, f_we + 3)].mean()) < sus_thr:
            continue
        f_lim = min(n_f, int(max_e / hop_s))
        cur = f_we
        dip = 0
        last_good = f_we
        while cur < f_lim:
            val = float(rms[cur])
            if sus_thr <= val <= ref * 2.8:
                dip = 0
                last_good = cur
            else:
                dip += 1
                if dip >= 3:
                    break
            cur += 1
        new_e = round(max(we, last_good * hop_s - WHISPER_LEAD), 2)
        if new_e - we >= 0.45:
            us[ui][2] = new_e
            for k in range(ui + 1, len(us)):
                us[k][1] = us[k][2] = new_e


def _validate_segment(words: list[tuple[str, float, float, float]], lrc_dur: float) -> bool:
    """Reject collapsed, low-confidence, wildly stretched, or gapped Whisper segments."""
    if not words:
        return False
    dur = words[-1][2] - words[0][1]
    if dur < 0.15:
        return False
    if sum(w[3] for w in words) / len(words) < MIN_PROB:
        return False
    if dur > max(12.0, lrc_dur * 2.5):
        return False
    for a, b in zip(words, words[1:]):
        if (b[1] - a[2]) > 4.5:
            return False
    return True


def _detect_language(model, audio_16k, lines: list[dict]) -> str:
    """Detect language from lyric script for CJK/Hangul, or audio for Latin-script songs."""
    detected_script = lyrics.script(" ".join(line["text"] for line in lines if line.get("text")))
    if detected_script in ("ko", "ja", "zh"):
        return detected_script
    try:
        import numpy as np
        import torch
        import whisper

        chunk_len = 30 * SAMPLE_RATE
        if len(audio_16k) > chunk_len:
            energy = lyrics.envelope(audio_16k, SAMPLE_RATE, hop=0.5)
            win = max(1, min(len(energy), 60))
            if len(energy) >= win:
                csum = np.concatenate([[0.0], np.cumsum(energy)])
                best_frame = int(np.argmax(csum[win:] - csum[:-win]))
                start = min(len(audio_16k) - chunk_len, int(best_frame * 0.5 * SAMPLE_RATE))
            else:
                start = 0
            clip = audio_16k[start:start + chunk_len]
        else:
            clip = audio_16k
        with torch.inference_mode():
            padded = whisper.pad_or_trim(clip)
            n_mels = getattr(getattr(model, "dims", None), "n_mels", 80)
            mel = whisper.log_mel_spectrogram(padded, n_mels=n_mels).to(model.device)
            _, probs = model.detect_language(mel)
        if probs:
            top_lang, top_prob = max(probs.items(), key=lambda kv: kv[1])
            if top_prob >= 0.4 and top_lang not in _NON_LATIN_LANGS:
                return top_lang
    except Exception:
        log.debug("Whisper language detection failed; defaulting to English", exc_info=True)
    return "en"


def _has_spoken_chars(text: str) -> bool:
    """True if text contains at least one letter or digit worth aligning."""
    return any(ch.isalnum() for ch in (text or ""))


def _match_word_spans(text: str, words: list[tuple[str, float, float, float]]) -> list[tuple[int, int, float, float]]:
    """Sequentially locate each Whisper word's (char_start, char_end, t_start, t_end) in ``text``."""
    folded_chars: list[str] = []
    orig_map: list[int] = []
    for idx, raw_ch in enumerate(text):
        for low_ch in raw_ch.lower():
            if low_ch == "\u0307":
                continue
            folded_chars.append(low_ch)
            orig_map.append(idx)
    lower_text = "".join(folded_chars)
    spans: list[tuple[int, int, float, float]] = []
    cursor = 0
    for w_text, st, en, _ in words:
        needle = "".join(ch for ch in w_text.lower() if not ch.isspace() and ch != "\u0307")
        if not needle:
            continue
        pos = lower_text.find(needle, cursor)
        if pos != -1:
            end_pos = pos + len(needle)
            spans.append((orig_map[pos], orig_map[end_pos - 1] + 1, st, en))
            cursor = end_pos
            continue
        # Fallback: skip punctuation/symbol differences character-by-character.
        needle_alnum = "".join(ch for ch in needle if ch.isalnum())
        if not needle_alnum:
            continue
        scan = cursor
        first = last = -1
        for ch in needle_alnum:
            found = lower_text.find(ch, scan, min(len(lower_text), scan + 8))
            if found == -1:
                first = -1
                break
            if first == -1:
                first = found
            last = found + 1
            scan = last
        if first != -1:
            spans.append((orig_map[first], orig_map[last - 1] + 1, st, en))
            cursor = last
    return spans


def map_words_to_units(
    text: str,
    words: list[tuple[str, float, float, float]],
    lead: float = WHISPER_LEAD,
) -> list[list]:
    """Map Whisper word timestamps onto KTVibes ``split_units(text)``, splitting CJK/Hangul words proportionally."""
    units = lyrics.split_units(text)
    if not units:
        return []
    spans = _match_word_spans(text, words)

    # Compute each unit's [char_start, char_end) in text.
    unit_ranges: list[tuple[int, int]] = []
    pos = 0
    for u in units:
        unit_ranges.append((pos, pos + len(u)))
        pos += len(u)

    # Group units by the first overlapping matched word span.
    span_units: dict[int, list[int]] = {}
    unit_span: list[int | None] = [None] * len(units)
    for ui, (ua, ub) in enumerate(unit_ranges):
        if not units[ui].strip():
            continue
        best_si = None
        best_overlap = 0
        for si, (sa, sb, _, _) in enumerate(spans):
            overlap = min(ub, sb) - max(ua, sa)
            if overlap > best_overlap:
                best_overlap = overlap
                best_si = si
        if best_si is not None:
            unit_span[ui] = best_si
            span_units.setdefault(best_si, []).append(ui)

    assigned: list[tuple[float, float] | None] = [None] * len(units)
    for si, idxs in span_units.items():
        _, _, st, en = spans[si]
        st = max(0.0, st - lead)
        en = max(st, en - lead)
        weights = [lyrics.weight(units[i]) for i in idxs]
        total_w = sum(weights) or len(idxs)
        dur = max(0.0, en - st)
        acc = 0.0
        for ui, w in zip(idxs, weights):
            a = st + dur * (acc / total_w)
            acc += w
            b = st + dur * (acc / total_w)
            assigned[ui] = (a, max(a, b))

    # Build monotonic result filling unmatched/punctuation units from neighbors.
    default_t = max(0.0, words[0][1] - lead) if words else 0.0
    result: list[list] = []
    last_end = default_t
    for i, u in enumerate(units):
        slot = assigned[i]
        if slot is not None:
            a, b = slot
            if a < last_end:
                a = last_end
            if b < a:
                b = a
            result.append([u, round(a, 2), round(b, 2)])
            last_end = b
        else:
            # Look ahead only when no unit has been timed yet so leading punctuation sits at the first word.
            if not any(assigned[:i]):
                nxt = next((assigned[j][0] for j in range(i + 1, len(units)) if assigned[j] is not None), last_end)
                t = max(last_end, nxt)
                result.append([u, round(t, 2), round(t, 2)])
                last_end = t
            else:
                result.append([u, round(last_end, 2), round(last_end, 2)])
    return result


def align(lines: list[dict], samples, rate: int, progress=None) -> set[int]:
    """Time units for every line Whisper aligns confidently. Returns aligned line indexes."""
    import numpy as np
    import torch
    import torchaudio.functional as F

    with _lock:
        model = _load()
        if progress:
            progress(0.0)
        mono = torch.as_tensor(samples, dtype=torch.float32)
        mono = mono.mean(dim=1) if mono.ndim == 2 else mono
        audio_16k = np.ascontiguousarray(F.resample(mono, rate, SAMPLE_RATE).numpy(), dtype=np.float32)
        duration = len(audio_16k) / SAMPLE_RATE

        lead_indices = [
            i for i, line in enumerate(lines)
            if line.get("text")
            and not line.get("exact")
            and (not lyrics.echo(line) or lyrics.is_standalone_echo(lines, i))
            and _has_spoken_chars(line["text"])
        ]
        echo_indices = [
            i for i, line in enumerate(lines)
            if line.get("text")
            and not line.get("exact")
            and lyrics.echo(line)
            and not lyrics.is_standalone_echo(lines, i)
            and _has_spoken_chars(line["text"])
        ]
        if not lead_indices and not echo_indices:
            if progress:
                progress(1.0)
            return set()

        lang = _detect_language(model, audio_16k, lines)
        if progress:
            progress(0.1)

        first_lrc_t = lines[lead_indices[0]]["t"] if lead_indices else None
        trimmed, trim_s = _trim_leading_silence(audio_16k, SAMPLE_RATE, first_lrc_t=first_lrc_t)
        rms_20ms, rms_thr = _rms_envelope(audio_16k, SAMPLE_RATE)
        aligned: set[int] = set()
        drifts: dict[int, float] = {}

        if lead_indices:
            text_block = "\n".join(lines[i]["text"] for i in lead_indices)
            extra_opts = {}
            if progress is not None:
                def _on_progress(done, total):
                    if total:
                        frac = min(1.0, max(0.0, done / total))
                        progress(round(0.1 + 0.8 * frac, 3))
                extra_opts["progress_callback"] = _on_progress
            result = model.align(
                trimmed,
                text_block,
                language=lang,
                original_split=True,
                token_step=100,
                fast_mode=False,
                verbose=None,
                **extra_opts,
            )
            if len(result.segments) != len(lead_indices):
                raise RuntimeError(
                    f"Whisper segment count mismatch: got {len(result.segments)}, expected {len(lead_indices)}"
                )
            prev_start = None
            for pos, index in enumerate(lead_indices):
                lrc_dur = max(0.5, lyrics.line_end(lines, index) - lines[index]["t"])
                cw = _clean_words(result.segments[pos].words, trim_s)
                if _validate_segment(cw, lrc_dur):
                    cw = _tighten_segment_words(
                        cw,
                        rms_20ms,
                        rms_thr,
                        lines[index]["t"],
                        local_drift=_local_drift(drifts, index),
                        prev_is_echo=index > 0 and lyrics.echo(lines[index - 1]) and (index - 1) not in aligned,
                    )
                    units = map_words_to_units(lines[index]["text"], cw)
                    if units and prev_start is not None and units[0][1] < prev_start - 0.5:
                        continue  # reject backward jump onto an earlier repeated line
                    lines[index]["units"] = units
                    aligned.add(index)
                    drifts[index] = units[0][1] - lines[index]["t"]
                    prev_start = units[0][1]

        if progress:
            progress(0.9)

        # Keep remaining unaligned lines (and split/standalone echoes) synced with nearby aligned
        # sections so lyrics.time_units() places them in <1 ms instead of extra 30 s Whisper calls.
        for index in range(len(lines)):
            if index in aligned or lines[index].get("exact"):
                continue
            drift = _local_drift(drifts, index)
            if abs(drift) < 0.5:
                continue
            prev_t = lines[index - 1]["t"] if index > 0 else 0.0
            if index > 0 and index - 1 in aligned and lines[index - 1].get("units") and not lyrics.echo(lines[index]):
                prev_t = max(prev_t, lines[index - 1]["units"][-1][2])
            next_t = duration
            for nxt in range(index + 1, len(lines)):
                if nxt in aligned and lines[nxt].get("units"):
                    next_t = lines[nxt]["units"][0][1]
                    break
            adjusted = lines[index]["t"] + drift
            if next_t > prev_t + 0.5 and lines[index].get("text"):
                adjusted = max(prev_t, min(next_t - 0.5, adjusted))
            elif next_t >= prev_t:
                adjusted = max(prev_t, min(next_t, adjusted))
            else:
                adjusted = max(prev_t, adjusted)
            lines[index]["t"] = round(adjusted, 2)

        _extend_sustained_line_ends(lines, aligned, rms_20ms, rms_thr, duration)

        if progress:
            progress(1.0)
        return aligned


def interpolate_unaligned(lines: list[dict], aligned: set[int], duration: float, floor_t: float = 0.0) -> None:
    """Linearly fill timestamps for unaligned lines between nearest aligned neighbors."""
    n = len(lines)
    i = 0
    while i < n:
        if i in aligned or not lines[i].get("text"):
            i += 1
            continue
        j = i
        while j + 1 < n and (j + 1) not in aligned and lines[j + 1].get("text"):
            j += 1
        prev_t = floor_t
        for p in range(i - 1, -1, -1):
            if p in aligned:
                pu = lines[p].get("units")
                prev_t = float(pu[-1][2]) if pu else float(lines[p]["t"])
                break
        next_t = duration
        for q in range(j + 1, n):
            if q in aligned:
                qu = lines[q].get("units")
                next_t = float(qu[0][1]) if qu else float(lines[q]["t"])
                break
        span = max(0.0, next_t - prev_t)
        weights = [_word_weight(lines[k]["text"]) for k in range(i, j + 1)]
        total_w = sum(weights) or len(weights)
        acc = 0.0
        for offset, w in enumerate(weights):
            k = i + offset
            lines[k]["t"] = round(prev_t + span * (acc / total_w), 2)
            acc += w
        i = j + 1


def _validate_plain_segment(words: list[tuple[str, float, float, float]]) -> bool:
    """Validate a plain-lyric aligned segment (no LRC duration hint available)."""
    if not words:
        return False
    dur = words[-1][2] - words[0][1]
    if dur < 0.12 or dur > 25.0:
        return False
    if sum(w[3] for w in words) / len(words) < 0.12:
        return False
    for a, b in zip(words, words[1:]):
        if (b[1] - a[2]) > 5.0:
            return False
    return True


def align_plain(lines: list[dict], samples, rate: int, progress=None) -> set[int]:
    """Align untimed plainLyrics directly against separated vocals using Whisper."""
    import numpy as np
    import torch
    import torchaudio.functional as F

    with _lock:
        model = _load()
        if progress:
            progress(0.0)
        mono = torch.as_tensor(samples, dtype=torch.float32)
        mono = mono.mean(dim=1) if mono.ndim == 2 else mono
        audio_16k = np.ascontiguousarray(F.resample(mono, rate, SAMPLE_RATE).numpy(), dtype=np.float32)
        duration = len(audio_16k) / SAMPLE_RATE

        spoken_indices = [
            i for i, line in enumerate(lines)
            if line.get("text") and _has_spoken_chars(line["text"])
        ]
        if not spoken_indices:
            raise RuntimeError("No lyric lines found to align")

        lang = _detect_language(model, audio_16k, lines)
        if progress:
            progress(0.1)

        trimmed, trim_s = _trim_leading_silence(audio_16k, SAMPLE_RATE, first_lrc_t=None)
        rms_20ms, rms_thr = _rms_envelope(audio_16k, SAMPLE_RATE)
        text_block = "\n".join(lines[i]["text"] for i in spoken_indices)
        extra_opts = {}
        if progress is not None:
            def _on_progress(done, total):
                if total:
                    frac = min(1.0, max(0.0, done / total))
                    progress(round(0.1 + 0.8 * frac, 3))
            extra_opts["progress_callback"] = _on_progress
        result = model.align(
            trimmed,
            text_block,
            language=lang,
            original_split=True,
            token_step=100,
            fast_mode=False,
            verbose=None,
            **extra_opts,
        )
        if len(result.segments) != len(spoken_indices):
            raise RuntimeError(
                f"Whisper segment count mismatch: got {len(result.segments)}, expected {len(spoken_indices)}"
            )

        aligned: set[int] = set()
        prev_start = None
        for pos, index in enumerate(spoken_indices):
            cw = _clean_words(result.segments[pos].words, trim_s)
            if not _validate_plain_segment(cw):
                continue
            cw = _tighten_segment_words(
                cw,
                rms_20ms,
                rms_thr,
                cw[0][1],
                local_drift=0.0,
            )
            units = map_words_to_units(lines[index]["text"], cw)
            if not units or (prev_start is not None and units[0][1] < prev_start - 0.5):
                continue
            lines[index]["units"] = units
            lines[index]["t"] = units[0][1]
            aligned.add(index)
            prev_start = units[0][1]

        if len(aligned) < max(1, len(spoken_indices) // 4):
            raise RuntimeError("Could not align unsynced lyrics to the vocals")

        interpolate_unaligned(lines, aligned, duration, floor_t=trim_s)
        _extend_sustained_line_ends(lines, aligned, rms_20ms, rms_thr, duration)
        if progress:
            progress(1.0)
        return aligned


def check_vocal_presence(audio_16k, no_vocals_16k=None) -> None:
    """Raise ValueError when the vocal stem looks silent or instrumental."""
    import numpy as np
    audio = np.asarray(audio_16k, dtype=np.float32)
    if not len(audio):
        raise ValueError("This track appears to be instrumental (too little singing detected).")
    v_rms = float(np.sqrt(np.mean(audio * audio)))
    energy = lyrics.envelope(audio, SAMPLE_RATE, hop=0.05)
    p95 = float(np.percentile(energy, 95)) if len(energy) else 0.0
    m_rms = 0.0
    if no_vocals_16k is not None and len(no_vocals_16k):
        inst = np.asarray(no_vocals_16k, dtype=np.float32)
        m_rms = float(np.sqrt(np.mean(inst * inst)))
    active_thr = max(0.015, m_rms * 0.08) if no_vocals_16k is not None else 0.015
    active_seconds = float((energy > active_thr).sum()) * 0.05
    if v_rms < 0.012 or p95 < 0.025 or (no_vocals_16k is not None and m_rms > 0.02 and v_rms / m_rms < 0.08) or active_seconds < 4.0:
        raise ValueError("This track appears to be instrumental (too little singing detected).")


def _active_fraction(rms_20ms, thr: float, start_s: float, end_s: float, hop_s: float = 0.02) -> float:
    import numpy as np
    if len(rms_20ms) == 0 or thr <= 0:
        return 1.0
    f0 = max(0, min(len(rms_20ms) - 1, int(start_s / hop_s)))
    f1 = max(f0 + 1, min(len(rms_20ms), int(math.ceil(end_s / hop_s))))
    return float(np.mean(rms_20ms[f0:f1] >= thr))


def transcribe_vocals(
    samples,
    rate: int,
    *,
    no_vocals=None,
    no_vocals_rate: int | None = None,
    progress=None,
) -> list[dict]:
    """Transcribe separated vocals with Whisper (GPU), filtering instrumentals and hallucinations."""
    import numpy as np
    import torch
    import torchaudio.functional as F

    mono = torch.as_tensor(samples, dtype=torch.float32)
    mono = mono.mean(dim=1) if mono.ndim == 2 else mono
    audio_16k = np.ascontiguousarray(F.resample(mono, rate, SAMPLE_RATE).numpy(), dtype=np.float32)

    no_vocals_16k = None
    if no_vocals is not None:
        inst_mono = torch.as_tensor(no_vocals, dtype=torch.float32)
        inst_mono = inst_mono.mean(dim=1) if inst_mono.ndim == 2 else inst_mono
        no_vocals_16k = np.ascontiguousarray(
            F.resample(inst_mono, no_vocals_rate or rate, SAMPLE_RATE).numpy(),
            dtype=np.float32,
        )

    # Gate instrumental tracks before loading or running Whisper.
    check_vocal_presence(audio_16k, no_vocals_16k)

    duration = len(audio_16k) / SAMPLE_RATE
    with _lock:
        model = _load()
        if progress:
            progress(0.05)
        trimmed, trim_s = _trim_leading_silence(audio_16k, SAMPLE_RATE, first_lrc_t=None)
        rms_20ms, rms_thr = _rms_envelope(audio_16k, SAMPLE_RATE)
        extra_opts = {}
        if progress is not None:
            def _on_progress(done, total):
                if total:
                    frac = min(1.0, max(0.0, done / total))
                    progress(round(0.1 + 0.8 * frac, 3))
            extra_opts["progress_callback"] = _on_progress
        result = model.transcribe(
            trimmed,
            verbose=None,
            vad=False,
            condition_on_previous_text=False,
            no_speech_threshold=0.6,
            compression_ratio_threshold=2.2,
            logprob_threshold=-1.0,
            regroup=True,
            **extra_opts,
        )
        raw_lines: list[dict] = []
        recent_keys: list[str] = []
        for seg in result.segments or []:
            text = (getattr(seg, "text", None) or "").strip()
            if not text or not _has_spoken_chars(text) or _HALLUCINATION_RE.fullmatch(text):
                continue
            st_raw = getattr(seg, "start", None)
            en_raw = getattr(seg, "end", None)
            st = (float(st_raw) + trim_s) if st_raw is not None and math.isfinite(float(st_raw)) else None
            en = (float(en_raw) + trim_s) if en_raw is not None and math.isfinite(float(en_raw)) else None
            cw = _clean_words(getattr(seg, "words", None), trim_s)
            if not cw:
                if st is None or en is None or en < st:
                    continue
                cw = [(text, st, en, 1.0)]
            seg_s, seg_e = cw[0][1], cw[-1][2]
            act_frac = _active_fraction(rms_20ms, rms_thr, seg_s, seg_e)
            if act_frac < 0.15:
                continue
            norm_k = re.sub(r"[\W_]+", "", text.casefold())
            no_speech = float(getattr(seg, "no_speech_prob", 0.0) or 0.0)
            if norm_k and len(norm_k) <= 40:
                run = 1
                for prev_k in reversed(recent_keys):
                    if prev_k == norm_k:
                        run += 1
                    else:
                        break
                if run >= 3 and (no_speech > 0.45 or act_frac < 0.40):
                    continue
                recent_keys.append(norm_k)
            else:
                recent_keys.clear()
            cw = _tighten_segment_words(cw, rms_20ms, rms_thr, cw[0][1], local_drift=0.0)
            units = map_words_to_units(text, cw)
            entry = {"t": units[0][1] if units else round(seg_s, 2), "text": text}
            if units:
                entry["units"] = units
            raw_lines.append(entry)

        if len(raw_lines) < 2:
            raise ValueError("Could not detect clear singing lyrics in this track.")

        aligned_set = {i for i, ln in enumerate(raw_lines) if ln.get("units")}
        _extend_sustained_line_ends(raw_lines, aligned_set, rms_20ms, rms_thr, duration)
        if progress:
            progress(1.0)
        return raw_lines
