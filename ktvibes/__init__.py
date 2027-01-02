import importlib.util
import os
import sys
import certifi

# uv's standalone Python on macOS has no CA bundle, which breaks model and NLTK downloads.
os.environ.setdefault("SSL_CERT_FILE", certifi.where())

# AMD's Windows rocm_sdk_core wheel bundles an older amdhip64_7.dll that can crash
# (0xC0000005) during GPU enumeration on newer Adrenalin drivers (especially with an
# AMD iGPU present). Preloading the driver's System32 copy before torch is imported
# avoids the crash without modifying the virtual environment.
if sys.platform == "win32" and importlib.util.find_spec("_rocm_sdk_core") is not None:
    _hip = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "amdhip64_7.dll")
    if os.path.isfile(_hip):
        import ctypes
        try:
            ctypes.WinDLL(_hip)
        except OSError:
            pass
