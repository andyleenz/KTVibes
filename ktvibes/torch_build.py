"""Installer probe. Run before syncing the project, with only the standard library."""
import os
import subprocess
import sys


def select_build(requested: str) -> str:
    choice = requested.lower() or "auto"
    if choice not in ("auto", "cpu", "cu128"):
        raise ValueError("KTVIBES_TORCH must be cpu, cu128 or auto")
    if sys.platform == "darwin":
        return "macos"  # both groups use native PyTorch here
    if choice != "auto":
        return choice
    # Driver utilities can remain after a GPU is removed. Require a real device index.
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=index", "--format=csv,noheader"],
            capture_output=True, timeout=5, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return "cpu"
    return "cu128" if any(line.strip().isdigit() for line in result.stdout.splitlines()) else "cpu"


if __name__ == "__main__":
    try:
        print(select_build(sys.argv[1] if len(sys.argv) > 1 else os.getenv("KTVIBES_TORCH", "")))
    except ValueError as error:
        sys.exit(str(error))
