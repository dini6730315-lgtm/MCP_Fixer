import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import os
# Tests must never pop up the real approval dialog.
os.environ.setdefault("CREATIVE_MCP_CONFIRM", "token")
