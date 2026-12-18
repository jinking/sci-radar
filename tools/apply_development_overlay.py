"""Apply the verified development overlay to an isolated baseline."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from knowledge.ops_overlay import main

if __name__ == "__main__":
    main()
