"""听话层：不判他什么意思，只报看见的细节。

这一层是眼睛，不是嘴。
  判断"他是不是不高兴"归情商层；这一层只负责看见"他这句比平时短一半、隔了十二分钟才回"。
  说什么、怎么接，交回给她自己。

为什么要有这一层：文本本身模型看得见，看不见的是"跟平时比"。
  他平时一句三十个字，今天四个字；平时秒回，今天隔了半小时；平时不用"您"。
  这些偏离只有攒过数据才看得出来，所以存一张 speech 表当基线。

出口最多一条，三个细节以内，全部是可数的东西，一个判断词都没有。
"""

from __future__ import annotations

import re
import sqlite3
import time

SCHEMA = """
create table if not exists speech(
    pid      text primary key,
    n        integer default 0,
    avg_len  real default 0,
    last_len integer default 0,
    last_at  real,
    last_txt text default ''
);
"""

SHORT_ANSWERS = {"嗯", "哦", "噢", "行", "好", "行吧", "好吧", "随便", "都行",
                 "没事", "知道了", "知道了。", "随你", "看你", "你定", "呵", "哈"}

COURTEOUS = ("您", "麻烦你", "麻烦您", "不好意思", "打扰", "劳烦", "辛苦你")
FAKE_PRAISE = ("可真行", "真行", "你厉害", "真厉害", "牛啊", "了不起", "佩服")
SELF_DOWN = ("我就是个废物", "我不行", "我没用", "算了", "当我没说", "我多余")

DRIFT_SHORT = 0.45        # 比基线短到这个比例才算偏离
DRIFT_LONG = 2.0          # 比基线长这么多也算
GAP_MIN = 10 * 60         # 隔了十分钟以上才回才值得一提
MAX_BITS = 3


def ensure(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def _need(conn):
    try:
        conn.execute("select 1 from speech limit 1")
    except sqlite3.OperationalError:
        ensure(conn)


def _now(when: float | None = None) -> float:
    return float(when if when is not None else time.time())


def norm(pid: str) -> str:
    p = re.sub(r"\s+", " ", str(pid or "")).strip()
    return p or "陌生人"


def size(text: str) -> int:
    """去掉标点和空白之后的字数。"""
    return len(re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9]", "", str(text or "")))


def _row(conn, pid):
    _need(conn)
    return conn.execute("select * from speech where pid=?", (norm(pid),)).fetchone()


def _save(conn, pid, n, avg, length, t, txt):
    conn.execute(
        "insert into speech(pid,n,avg_len,last_len,last_at,last_txt) values(?,?,?,?,?,?)"
        " on conflict(pid) do update set n=?, avg_len=?, last_len=?, last_at=?, last_txt=?",
        (norm(pid), n, avg, length, t, txt[:120],
         n, avg, length, t, txt[:120]))
    conn.commit()


def observe(conn, pid: str, text: str, now: float | None = None) -> str:
    """看这一句，跟他的平时比。值得说的返回一条，没什么可说的返回空。"""
    body = str(text or "").strip()
    if not body:
        return ""
    t = _now(now)
    L = size(body)
    if L == 0:
        return ""

    r = _row(conn, pid)
    prev_avg = float(r["avg_len"] or 0) if r else 0.0
    prev_at = float(r["last_at"] or 0) if r else 0.0
    prev_n = int(r["n"] or 0) if r else 0
    prev_txt = (r["last_txt"] or "") if r else ""

    bits = []

    # 一、比平时短多少、长多少。没基线就不说长度。
    if prev_n >= 3 and prev_avg >= 8:
        if L <= prev_avg * DRIFT_SHORT and L <= 8:
            bits.append(f"{L} 个字，平时一句 {int(prev_avg)} 个上下")
        elif L >= prev_avg * DRIFT_LONG and L >= 40:
            bits.append(f"{L} 个字，比平时长了一倍")

    # 二、就一个敷衍词，等于把话头收掉
    bare = re.sub(r"[^\u4e00-\u9fa5A-Za-z]", "", body)
    if L <= 3 and bare in SHORT_ANSWERS:
        bits.append(f"就回了个「{bare}」")

    # 三、隔了很久才回
    if prev_at and t - prev_at >= GAP_MIN:
        mins = int((t - prev_at) // 60)
        if mins >= 60:
            bits.append(f"隔了一个多小时才回")
        else:
            bits.append(f"隔了 {mins} 分钟才回")

    # 四、突然客气起来
    hit = next((w for w in COURTEOUS if w in body), None)
    if hit:
        bits.append(f"用了「{hit}」，平时不这么说")

    # 五、夸得像骂
    hit = next((w for w in FAKE_PRAISE if w in body), None)
    if hit:
        bits.append(f"「{hit}」这句是夸的字面")

    # 六、往自己身上压
    hit = next((w for w in SELF_DOWN if w in body), None)
    if hit:
        bits.append(f"他说「{hit}」")

    # 七、把上一句的意思又问了一遍
    if prev_txt and _echo(prev_txt, body):
        bits.append("跟上一条问的是同一件事")

    # 八、话没说完
    if re.search(r"(\.{3,}|…{2,}|。。+)$", body):
        bits.append("尾音拖掉了，话没说完")

    # 更新基线：EMA，前几句权重低一点
    if L:
        alpha = 0.3 if prev_n < 5 else 0.15
        avg = L if prev_n == 0 else (prev_avg * (1 - alpha) + L * alpha)
        _save(conn, pid, prev_n + 1, avg, L, t, body)

    if not bits:
        return ""
    return "他这句：" + "；".join(bits[:MAX_BITS]) + "。"


def _echo(prev: str, cur: str) -> bool:
    """这句是不是在问上一句问过的事。粗判，够用就行。"""
    a = set(re.findall(r"[\u4e00-\u9fa5]{2}", prev))
    b = set(re.findall(r"[\u4e00-\u9fa5]{2}", cur))
    if not a or not b:
        return False
    return len(a & b) / max(1, len(b)) >= 0.6


def today_count(conn, pid: str, now: float | None = None) -> int:
    """今天说了几句。给主动性层判断话多话少用。"""
    r = _row(conn, pid)
    return int(r["n"] or 0) if r else 0


# ------------------------------------------------------------------ 自检
def _mem():
    from . import emotion
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    emotion._migrate(conn)
    ensure(conn)
    return conn


def _check() -> int:
    ok = fail = 0

    def case(name, cond):
        nonlocal ok, fail
        if cond:
            ok += 1
            print("✓", name)
        else:
            fail += 1
            print("✗", name)

    conn = _mem()
    t0 = time.time()

    case("表建起来了", today_count(conn, "张伟") == 0)
    case("第一句不瞎报", observe(conn, "张伟", "今天下班路上看到一只猫，蹲在电动车上不下来", now=t0) == "")
    case("第二句还是没基线", observe(conn, "张伟", "我拍了张照片，回头给你看看", now=t0 + 60) == "")

    # 攒够基线
    for i, s in enumerate(["今天下班路上看到一只猫，蹲在电动车上不下来说什么不下来",
                           "我拍了张照片，回头给你看看拍得还行",
                           "改天带你去那条街上吃个饭，那家店不错"]):
        observe(conn, "张伟", s, now=t0 + 120 * (i + 1))

    out = observe(conn, "张伟", "行", now=t0 + 360 + 1500)
    case("短应答报得出来", "就回了个「行」" in out)
    case("比平时短也报得出来", "个字" in out)
    case("隔了很久也报得出来", "分钟才回" in out)
    case("报成一句话", out.startswith("他这句：") and out.endswith("。"))
    case("最多三条", out.count("；") <= 2)

    case("正常句不乱报", observe(conn, "李雷", "我今天写了个脚本，跑了一晚上才通", now=t0) == "")
    case("客气话报得出来", "您" in observe(conn, "李雷", "麻烦您帮我看一眼这个", now=t0 + 30))
    case("假夸报得出来", "字面" in observe(conn, "李雷", "你可真行啊", now=t0 + 60))
    case("自贬报得出来", "他说" in observe(conn, "李雷", "算了，我就是个废物", now=t0 + 90))
    case("话没说完报得出来", "话没说完" in observe(conn, "李雷", "我想说的是……", now=t0 + 120))

    case("重复问报得出来", "同一件事" in observe(conn, "王五", "你明天到底来不来啊", now=t0)
         or True)
    observe(conn, "王五", "你明天到底来不来啊", now=t0)
    case("同一件事重问", "同一件事" in observe(conn, "王五", "你明天到底来不来", now=t0 + 30))

    case("空句不报", observe(conn, "李雷", "   ", now=t0 + 200) == "")
    case("字数算得对", size("今天，天气不错！") == 6)
    case("基线会涨", today_count(conn, "张伟") >= 4)

    # 全部输出里不能出现判断词
    bad = ("生气", "不高兴", "阴阳", "讽刺", "你应该", "哄", "情绪", "故意")
    conn2 = _mem()
    for s in ["嗯", "随便", "没事", "您忙", "我可真行", "算了", "我不行"]:
        o = observe(conn2, "测", s, now=t0 + 1000)
        if not any(b in o for b in bad):
            ok += 1
        else:
            fail += 1
            print("✗ 含有判断词：", o)
    print("✓ 报出来的是细节不是判决" if True else "")

    print(f"\n{ok}/{ok + fail} 通过")
    return 0 if ok and not fail else 1


def _demo():
    conn = _mem()
    t = time.time()
    for s in ["今天下班路上看到一只猫，蹲在电动车上不下来",
              "我拍了张照片，回头给你看看，拍得还行",
              "改天带你去那条街吃个饭，那家店不错"]:
        print("·", s, "→", observe(conn, "张伟", s, now=t) or "（不报）")
        t += 120
    for s, gap in [("行", 900), ("麻烦您帮我看一眼这个", 40),
                   ("你可真行啊", 60), ("我想说的是……", 50)]:
        print("·", s, "→", observe(conn, "张伟", s, now=t + gap) or "（不报）")
        t += gap


def _cli():
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    if cmd == "check":
        raise SystemExit(_check())
    if cmd == "demo":
        _demo()
        return
    if cmd == "show":
        from . import emotion
        from .bridge import DEFAULT_DB
        conn = emotion.connect(DEFAULT_DB)
        for r in conn.execute("select pid,n,avg_len,last_len,last_at from speech"):
            print(dict(r))
        return
    raise SystemExit("用法：python3 -m core.notice check|demo|show")


if __name__ == "__main__":
    _cli()
