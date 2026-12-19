"""One lazily loaded model on CUDA/ROCm, Intel XPU, Apple MPS, or CPU. Run: uv run python -m ktvibes.separate AUDIO OUTPUT_DIR"""
import logging
from pathlib import Path
import sys
import threading
import time
import torch
from demucs.apply import apply_model
from demucs.audio import AudioFile
from demucs.pretrained import get_model
from . import device as compute_device
from . import stems as stem_files

log = logging.getLogger(__name__)
_model = None
_selected = None
_lock = threading.Lock()

def _device() -> str:
    return _selected or compute_device.select()

def _load():
    global _model, _selected
    if _model is None:
        _selected = compute_device.select()
        _model = get_model("htdemucs").to(_selected).eval()
        log.info("Separation model loaded on %s", compute_device.describe(_selected))

def warm():
    """Load the model ahead of the first song, so its preparation doesn't wait on it."""
    with _lock:
        _load()

class _Chunks:
    """Stands in for demucs's tqdm: reports each chunk of the song the model finishes, as a fraction."""
    def __init__(self, progress):
        self.progress = progress

    def tqdm(self, chunks, **_):
        chunks = list(chunks)
        for done, chunk in enumerate(chunks, 1):
            yield chunk
            self.progress(SEPARATING * done / len(chunks))

SEPARATING = 0.65  # the model's share of the step's time; encoding the two stems takes the rest

def separate(source: Path, destination: Path, progress=None) -> tuple[float, float]:
    """Write vocals.opus and no_vocals.opus; returns (seconds taken, playback gain).
    progress(fraction) is called from this thread as the model works through the song."""
    import demucs.apply
    started = time.monotonic()
    with _lock:
        _load()
        audio = AudioFile(str(source)).read(streams=0, samplerate=_model.samplerate, channels=_model.audio_channels)
        reference = audio.mean(0)
        mean, std = reference.mean(), reference.std().clamp_min(1e-8)
        # Only this thread runs the model (the lock), so swapping demucs's progress bar is safe here.
        bar, demucs.apply.tqdm = demucs.apply.tqdm, _Chunks(progress) if progress else demucs.apply.tqdm
        try:
            with torch.inference_mode():
                stems = apply_model(_model, ((audio - mean) / std)[None], device=_device(), shifts=1, split=True, overlap=0.25, progress=bool(progress))[0].cpu()
        finally:
            demucs.apply.tqdm = bar
        stems = stems * std + mean
        index = _model.sources.index("vocals")
        vocals = stems[index]
        instrumental = sum(stems[i] for i in range(len(stems)) if i != index)
        destination.mkdir(parents=True, exist_ok=True)
        gain = stem_files.write(destination, vocals.T.numpy(), instrumental.T.numpy(), _model.samplerate)
    return time.monotonic() - started, gain

if __name__ == "__main__":
    seconds, gain = separate(Path(sys.argv[1]), Path(sys.argv[2]))
    print(f"Separation: {seconds:.1f}s, playback gain {gain:.3f}")
