"""使用率抓取命令行入口；实现见 `src/pkbattle/team/usage_fetch.py`。

用法：
    python tools/fetch_usage.py
    python tools/fetch_usage.py --season M-5 --format single
    python tools/fetch_usage.py --seasons M-4,M-5
    python tools/fetch_usage.py --slug garchomp
    python tools/fetch_usage.py --slug garchomp --force
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pkbattle.team.usage_fetch import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
