"""网感模块自检：学梗 + 听话。情绪系统的自检在 core.selftest，两边分开跑。"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

LAYERS = [
    ("学梗", ["-m", "core.learn", "check"]),
    ("听话", ["-m", "core.notice", "check"]),
    ("嘴形", ["-m", "core.mouth", "check"]),
]


def main():
    rows, bad = [], []
    for name, args in LAYERS:
        r = subprocess.run([sys.executable] + args, cwd=ROOT,
                           capture_output=True, text=True, timeout=180)
        out = (r.stdout or "") + (r.stderr or "")
        tail = ""
        for line in reversed(out.strip().splitlines()):
            if "通过" in line or "failed" in line:
                tail = line.strip()
                break
        ok = r.returncode == 0
        rows.append((name, tail, "通过" if ok else "没通过"))
        if not ok:
            bad.append(name)

    print(f"{'层':<8}{'自检项':<10}{'结果':<8}")
    print("-" * 40)
    for name, tail, res in rows:
        print(f"{name:<8}{tail:<10}{res:<8}")
    print("-" * 40)
    print("网感全通过" if not bad else "没过的层：" + "、".join(bad))
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
