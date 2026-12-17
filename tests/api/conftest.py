import sys
from pathlib import Path

# Make `app` importable the same way uvicorn runs it (cwd = apps/api).
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "api"))
