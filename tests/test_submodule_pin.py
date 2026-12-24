import subprocess, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SUB = ROOT / "third_party" / "whatsapp-mcp-server"
PIN = "1e48277380039d791e9575a963b2b70743c6c7f9"


class PinTest(unittest.TestCase):
    def test_pinned_commit(self):
        if not (SUB / ".git").exists():
            self.skipTest("submodule not initialised")
        out = subprocess.run(["git", "-C", str(SUB), "rev-parse", "HEAD"],
                             capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual(out, PIN)
