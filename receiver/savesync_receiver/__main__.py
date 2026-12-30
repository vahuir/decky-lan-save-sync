"""Entry point, from source or frozen by PyInstaller."""

import sys
from pathlib import Path

# In a source checkout the shared core lives in ../../py_modules.
_ROOT = Path(__file__).resolve().parents[2]
if (_ROOT / "py_modules").is_dir():
    sys.path.insert(0, str(_ROOT / "py_modules"))
    sys.path.insert(0, str(_ROOT / "receiver"))

from savesync_receiver.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
