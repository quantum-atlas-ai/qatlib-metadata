from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "python"))
from qatlib_metadata.cli import main
raise SystemExit(main(["inventory", *sys.argv[1:]]))
