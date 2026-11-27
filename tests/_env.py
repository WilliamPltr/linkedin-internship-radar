"""Imported first by every test: points RADAR_HOME to a throw-away copy (never your real data)."""
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOME = Path(tempfile.mkdtemp(prefix="radar-test-"))
shutil.copy(ROOT / "config.toml", HOME / "config.toml")
shutil.copy(ROOT / "examples" / "finance-paris.toml", HOME / "config.local.toml")
os.environ["RADAR_HOME"] = str(HOME)
atexit.register(shutil.rmtree, HOME, True)
sys.path.insert(0, str(ROOT))
