import sys
from pathlib import Path

# Make `data_sync` importable the same way the CLI runs it (cwd = apps/trading).
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "trading"))
