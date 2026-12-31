import subprocess
from pathlib import Path


def test_band_sketch():
    program = Path(__file__).resolve().parents[1] / "build" / "band.bin"
    out = subprocess.run([program], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and "ALL PASSED" in out.stdout, out.stdout[-800:] + out.stderr
