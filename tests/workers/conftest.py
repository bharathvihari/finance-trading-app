import sys
from pathlib import Path

# Make `jobs` importable the same way the worker runs it (cwd = apps/workers).
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "workers"))
