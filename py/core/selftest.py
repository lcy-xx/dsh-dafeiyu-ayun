"""一条命令跑完所有层的自检，出一张表。

    python3 -m core.selftest

每层都是独立进程跑的，一层炸了不影响别的层跑完——这样一次就能看见
到底哪几层坏了，而不是修一个再发现下一个。
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

LAYERS = [
    ("基础情绪", ["-m", "core.emotion", "check"]),
    ("高级情绪", ["-m", "core.advanced", "check"]),
    ("情绪调制", ["-m", "core.modulate", "check"]),
    ("情商层", ["-m", "core.eq", "check"]),
    ("多轮走向", ["-m", "core.turns", "check"]),
    ("抽象因子", ["-m", "core.style", "check"]),
    ("人物记录", ["-m", "core.people", "check"]),
    ("处境拼装", ["-m", "core.compose"]),
    ("自己状态", ["-m", "core.selfstate", "check"]),
    ("主动性", ["-m", "core.proactive", "check"]),
    ("念头", ["-m", "core.think", "check"]),
    ("生活线", ["-m", "core.life", "check"]),
    ("权限", ["-m", "core.guard", "check"]),
    ("手", ["-m", "core.tools_local"]),
    ("网关", ["-m", "core.bridge", "check"]),
]

NUM = re.compile(r"(\d+)/(\d+)")


def run(argv: list[str]) -> tuple[int, str]:
    try:
        p = subprocess.run([sys.executable, *argv], cwd=str(ROOT),
                           capture_output=True, text=True, timeout=180)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "超时"
    except Exception as e:                       # noqa: BLE001
        return 125, str(e)


def main() -> int:
    rows, bad = [], []
    for name, argv in LAYERS:
        rc, out = run(argv)
        m = NUM.findall(out)
        if m:
            score = f"{m[-1][0]}/{m[-1][1]}"
        else:
            good, bad_ = out.count("✓"), out.count("✗")
            score = f"{good}/{good + bad_}" if good + bad_ else "—"
        ok = rc == 0
        if not ok:
            bad.append(name)
        rows.append((name, " ".join(argv[2:]), score, "通过" if ok else f"退出 {rc}"))

    w = max(len(r[0]) for r in rows) + 2
    print(f"{'层'.ljust(w)}{'自检项'.ljust(10)}{'通过'.ljust(8)}结果")
    print("-" * 58)
    for name, _, score, res in rows:
        print(f"{name.ljust(w)}{score.ljust(10)}{'':8}{res}")
    print("-" * 58)

    if bad:
        print(f"没过的层：{'、'.join(bad)}")
        return 1
    print(f"{len(rows)} 层全通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())