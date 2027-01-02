"""Select the compute device for separation and alignment (CUDA/ROCm, Intel XPU, Apple MPS, or CPU)."""
import os


def _best_cuda(torch) -> str:
    """Pick the best CUDA/ROCm GPU when several are present (e.g. an idle discrete GPU alongside an iGPU).

    Prefers discrete GPUs over integrated GPUs, breaking ties by VRAM size.
    """
    count = torch.cuda.device_count()
    if count <= 1:
        return "cuda:0" if count == 1 else "cuda"

    def rank(index: int) -> tuple[int, int]:
        props = torch.cuda.get_device_properties(index)
        integrated = getattr(props, "is_integrated", 0)
        return (0 if integrated else 1, getattr(props, "total_memory", 0))

    return f"cuda:{max(range(count), key=rank)}"


def select() -> str:
    """Return the PyTorch device string to run models on.

    Respects KTVIBES_DEVICE (e.g. 'cpu', 'cuda:0', 'cuda:1', 'xpu', 'mps') when set.
    """
    override = os.environ.get("KTVIBES_DEVICE", "").strip().lower()
    if override:
        return override
    import torch
    if torch.cuda.is_available():
        return _best_cuda(torch)
    if hasattr(torch, "xpu") and torch.xpu.is_available():
        return "xpu"
    if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def describe(device: str) -> str:
    """Human-readable label for logging (e.g. 'cuda:0 (AMD Radeon RX 9070 XT, 15.9 GiB)')."""
    import torch
    dev = device.strip().lower()
    if dev.startswith("cuda") and torch.cuda.is_available():
        try:
            index = int(dev.split(":", 1)[1]) if ":" in dev else 0
            props = torch.cuda.get_device_properties(index)
            vram = props.total_memory / (1024 ** 3)
            return f"{device} ({props.name}, {vram:.1f} GiB)"
        except Exception:
            return device
    if dev.startswith("xpu") and hasattr(torch, "xpu") and torch.xpu.is_available():
        try:
            index = int(dev.split(":", 1)[1]) if ":" in dev else 0
            return f"{device} ({torch.xpu.get_device_name(index)})"
        except Exception:
            return device
    return device
