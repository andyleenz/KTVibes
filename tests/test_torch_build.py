import subprocess
import unittest
from unittest.mock import patch

from ktvibes.torch_build import select_build


@patch("ktvibes.torch_build.subprocess.run")
@patch("ktvibes.torch_build.sys.platform", "win32")
class TorchBuildTests(unittest.TestCase):
    def test_auto_requires_a_device_index(self, run):
        for output in (b"", b"No devices were found\r\n", b"Driver error 999\n"):
            run.return_value.stdout = output
            self.assertEqual(select_build("auto"), "cpu")
        run.return_value.stdout = b"0\r\n1\r\n"
        self.assertEqual(select_build("auto"), "cu128")
        run.assert_called_with(["nvidia-smi", "--query-gpu=index", "--format=csv,noheader"],
                               capture_output=True, timeout=5, check=True)

    def test_missing_stale_or_hung_driver_uses_cpu(self, run):
        for failure in (FileNotFoundError(), subprocess.CalledProcessError(1, "nvidia-smi", output=b"0"),
                        subprocess.TimeoutExpired("nvidia-smi", 5)):
            run.side_effect = failure
            self.assertEqual(select_build(""), "cpu")

    def test_explicit_build_skips_detection(self, run):
        self.assertEqual(select_build("CPU"), "cpu")
        self.assertEqual(select_build("cu128"), "cu128")
        with self.assertRaises(ValueError):
            select_build("unknown")
        run.assert_not_called()

    def test_mac_uses_native_build(self, run):
        with patch("ktvibes.torch_build.sys.platform", "darwin"):
            self.assertEqual(select_build("auto"), "macos")
        run.assert_not_called()
