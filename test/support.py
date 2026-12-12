import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


class TempCase(unittest.TestCase):
    """Keep every test's settings, state files and repositories isolated."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        state = str(self.root / "state")
        env = {name: value for name, value in os.environ.items()
               if not name.startswith("GIT_RELAY_")}
        env.update(GIT_RELAY_HISTORY=str(self.root / "history"),
                   GIT_RELAY_TRAFFIC=str(self.root / "traffic.sqlite3"),
                   LOCALAPPDATA=state, XDG_STATE_HOME=state)
        isolation = patch.dict(os.environ, env, clear=True)
        isolation.start()
        self.addCleanup(isolation.stop)
