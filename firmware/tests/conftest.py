"""Skip the simulated-board tests when they have not been built (see README.md)."""
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE / "car"), str(HERE / "dispenser")]
if not (HERE / "build" / "car.bin").exists() or shutil.which("mosquitto") is None:
    collect_ignore_glob = ["*/test_*.py"]
