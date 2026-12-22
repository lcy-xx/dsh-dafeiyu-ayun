"""好恶：她心里给每个人记的那笔账。

情绪是分钟级的，气一小时就散了。这层是月级的：喜欢谁、烦谁、信不信得过，
攒很久才成形，也不会自己散。两码事，别混。

两个维度分开记，因为真人身上这两样经常对不上：
  顺眼    想不想跟这个人待着。爱听他说话、愿意见他、被他挤兑不恼
  信得过  事能不能托。答应的事做到了没有、背后说不说人

一个朋友可以很好玩但靠不住（顺眼高、信得过低），
一个长辈可以很靠得住但处着累（信得过高、顺眼低）。只记一个数就出不来这种。

推进靠事，不靠话。不是每句都算——刷屏二十句闲聊不该涨分。
事分大小：日常的夸一句只动零点零几，「背着她说坏话」这种一把能翻盘。

出口两样：
  一句话 给处境用，说她对这人的底子
  倍数   给情绪层用，同样一句难听话，喜欢的人说是玩笑，烦的人说就是找茬
"""

from __future__ import annotations

import sqlite3
import time

SCHEMA = """
create table if not exists likes(
    pid      text,
    person   text,
    warm     real default 0,
    trust    real default 0,
    up       integer default 0,
    down     integer default 0,
    first_at real,
    last_at  real,
    why      text default '',
    primary key(pid, person)
);
"""

BASE = 0.0
HALF_DAYS = 45.0        # 多久不提这人，账往中间回一半。比情绪慢得多，比一辈子快
WARM_HI = 0.40          # 过了这条线算顺眼
WARM_LO = -0.30         # 低过这条线算烦
TRUST_HI = 0.35
TRUST_LO = -0.25

# 什么事动多少。日常的都很小，只有大事能翻盘。
EVENTS = {
    "praised":     {"warm": 0.06, "trust": 0.02, "up": 1, "why": "夸过她"},
    "affectionate": {"warm": 0.10, "trust": 0.03, "up": 1, "why": "跟她示好"},
    "comforted":   {"warm": 0.08, "trust": 0.06, "up": 1, "why": "安慰过她"},
    "sad":         {"warm": 0.03, "trust": 0.03, "up": 1, "why": "跟她说了心里话"},
    "mocked":      {"warm": -0.05, "trust": 0.00, "down": 1, "why": "挤兑过她"},
    "questioned":  {"warm": -0.03, "trust": -0.06, "down": 1, "why": "疑过她"},
    "scolded":     {"warm": -0.10, "trust": -0.08, "down": 1, "why": "凶过她"},
    "urgent":      {"warm": -0.04, "trust": 0.00, "down": 1, "why": "催过她"},
    "ignored":     {"warm": -0.07, "trust": -0.05, "down": 1, "why": "晾过她"},
    # 大事件：这两样一把能翻盘，所以单独列，不跟日常混
    "saved":       {"warm": 0.40, "trust": 0.35, "up": 3, "why": "帮过她大忙"},
    "betrayed":    {"warm": -0.70, "trust": -0.75, "down": 3, "why": "背后捅过她"},
    "forgotten":   {"warm": -0.20, "trust": -0.10, "down": 2, "why": "把她的事忘了"},
    # 只掉信任不掉好感的：答应的事没办。现实里最能说明"这人靠不住"
    "flaky":       {"warm": -0.02, "trust": -0.18, "down": 1, "why": "答应的事没办"},
}

# 只有这几件值得挂在那句话后面。日常的夸一句凶一句不进句子，
# 不然会读出「顺眼，打那回凶过她」这种别扭话
BIG_WHY = {"帮过她大忙", "背后捅过她", "把她的事忘了"}

NEGATIVE = {"mocked", "questioned", "scolded", "urgent", "ignored",
            "betrayed", "forgotten"}
POSITIVE = {"praised", "affectionate", "comforted", "sad", "saved"}


def ensure(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def _need(conn):
    try:
        conn.execute("select 1 from likes limit 1")
    except sqlite3.OperationalError:
        ensure(conn)


def _now(when=None):
    return time.time() if when is None else when


def _clamp(x):
    return max(-1.0, min(1.0, float(x)))


def _row(conn, person, pid="默认"):
    _need(conn)
    return conn.execute("select * from likes where pid=? and person=?",
                        (str(pid or "默认"), str(person or ""))).fetchone()


def _half(conn, person, pid, now):
    """好久没提这人，账往中间回。不写库，读的时候算。"""
    r = _row(conn, person, pid)
    if r is None:
        return None
    last = r["last_at"] or now
    days = max(0.0, (now - last) / 86400.0)
    k = 0.5 ** (days / HALF_DAYS)
    return {"warm": r["warm"] * k, "trust": r["trust"] * k,
            "up": r["up"], "down": r["down"], "why": r["why"] or "",
            "days": days}


def get(conn, person, pid="默认", now=None) -> dict:
    d = _half(conn, person, pid, _now(now))
    if d is None:
        return {"warm": BASE, "trust": BASE, "up": 0, "down": 0,
                "why": "", "days": 0.0, "known": False}
    d["known"] = True
    return d


def bump(conn, person, kind: str, text: str = "", now=None,
         pid="默认") -> dict:
    """记一笔。不看这事说得多好听，只看是什么事。"""
    ev = EVENTS.get(kind)
    if not ev or not str(person or "").strip():
        return get(conn, person, pid, now)
    t = _now(now)
    cur = get(conn, person, pid, now=t)
    warm = _clamp(cur["warm"] + ev.get("warm", 0.0))
    trust = _clamp(cur["trust"] + ev.get("trust", 0.0))
    why = ev.get("why") or (text or "")[:40]
    _need(conn)
    conn.execute(
        "insert into likes(pid,person,warm,trust,up,down,first_at,last_at,why)"
        " values(?,?,?,?,?,?,?,?,?)"
        " on conflict(pid,person) do update set"
        " warm=?, trust=?, up=up+?, down=down+?, last_at=?, why=?",
        (str(pid or "默认"), str(person), warm, trust,
         ev.get("up", 0), ev.get("down", 0), t, t, why,
         warm, trust, ev.get("up", 0), ev.get("down", 0), t, why))
    conn.commit()
    return {"warm": warm, "trust": trust,
            "up": cur["up"] + ev.get("up", 0), "down": cur["down"] + ev.get("down", 0),
            "why": why, "days": 0.0, "known": True}


def bias(conn, person, pid="默认", now=None) -> float:
    """综合一个数 −1 到 1，给情绪层当倍数用。信得过占的份量轻一点。"""
    d = get(conn, person, pid, now=now)
    return _clamp(d["warm"] * 0.7 + d["trust"] * 0.3 * 0.7)


def gate(conn, person, kind: str, pid="默认", now=None) -> float:
    """同样一句话，从谁嘴里说出来，落到她身上轻重不一样。

    喜欢的 0.6，烦的 1.5。夸她的话反过来：烦的人夸，她先犯嘀咕。
    """
    if kind not in NEGATIVE and kind not in POSITIVE:
        return 1.0
    b = bias(conn, person, pid, now=now)
    if kind in NEGATIVE:
        if b >= WARM_HI:
            return 0.60
        if b <= WARM_LO:
            return 1.50
        return 1.0
    if b <= WARM_LO:
        return 0.50
    if b >= WARM_HI:
        return 1.20
    return 1.0


def line(conn, person, pid="默认", now=None) -> str:
    """给处境的一句话。空着就说明还不认识，别硬编。"""
    d = get(conn, person, pid, now=now)
    if not d["known"]:
        return ""
    w, t = d["warm"], d["trust"]
    if w >= WARM_HI and t >= TRUST_HI:
        feel = "顺眼，事也托得住"
    elif w >= WARM_HI and t <= TRUST_LO:
        feel = "待着舒服，但他的话得打个折"
    elif w <= WARM_LO and t >= TRUST_HI:
        feel = "处着不痛快，可这事只能找他"
    elif w >= WARM_HI:
        feel = "顺眼，还没到能把事托给他的地步"
    elif w <= WARM_LO:
        feel = "看着就烦"
    elif t >= TRUST_HI:
        feel = "谈不上多喜欢，事倒是办得牢"
    elif t <= TRUST_LO:
        feel = "不讨厌，就是不敢把事交给他"
    else:
        feel = "客客气气，还没看出什么"
    out = f"这人在她心里：{feel}"
    why = (d["why"] or "").strip()
    if why in BIG_WHY:
        out += f"，打那回{why}"
    return out + "。"


def forget(conn, person, pid="默认") -> bool:
    """这人从此不提了，账也抹掉。"""
    _need(conn)
    conn.execute("delete from likes where pid=? and person=?",
                 (str(pid or "默认"), str(person)))
    conn.commit()
    return True


def table(conn, pid="默认", n=10) -> list:
    _need(conn)
    rows = conn.execute(
        "select person, warm, trust, up, down, why from likes"
        " where pid=? order by last_at desc limit ?", (str(pid or "默认"), n)).fetchall()
    return [dict(r) for r in rows]


# ------------------------------------------------------------------ 自检
def _mem():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure(conn)
    return conn


def _check() -> int:
    n = 0
    c = _mem()
    T = 1000000.0

    # 1 没见过的人，账户是空的，不出声
    d = get(c, "张伟", now=T)
    assert d["known"] is False and d["warm"] == 0.0
    assert line(c, "张伟", now=T) == "", "没见过的人不该有态度"
    n += 2

    # 2 夸一句涨一点，但只涨一点
    bump(c, "张伟", "praised", now=T)
    d = get(c, "张伟", now=T)
    assert 0.0 < d["warm"] < 0.10, d["warm"]
    n += 1

    # 3 闲聊不在事件表里，记不进账（刷屏二十句也不涨分）
    for _ in range(20):
        bump(c, "李四", "light_chat", now=T)
    assert get(c, "李四", now=T)["known"] is False
    n += 1

    # 4 一把翻盘：本来挺顺眼，被背刺一次就翻过去
    c2 = _mem()
    for _ in range(6):
        bump(c2, "王五", "affectionate", now=T)
    assert get(c2, "王五", now=T)["warm"] > 0.3, "夸了六次还不熟"
    bump(c2, "王五", "betrayed", now=T)
    d = get(c2, "王五", now=T)
    assert d["warm"] < 0, f"背刺之后还是正的：{d['warm']}"
    n += 2

    # 5 两个维度能分开：处着舒服但靠不住
    c3 = _mem()
    for _ in range(8):
        bump(c3, "老刘", "affectionate", now=T)
    for _ in range(3):
        bump(c3, "老刘", "flaky", now=T)
    d = get(c3, "老刘", now=T)
    assert d["warm"] > 0 and d["trust"] < 0, d
    assert "打个折" in line(c3, "老刘", now=T), line(c3, "老刘", now=T)
    n += 2

    # 6 同样一句难听话，轻重不一样
    c4 = _mem()
    for _ in range(6):
        bump(c4, "亲近", "affectionate", now=T)
    for _ in range(6):
        bump(c4, "讨厌", "scolded", now=T)
    g_hi = gate(c4, "亲近", "scolded", now=T)
    g_lo = gate(c4, "讨厌", "scolded", now=T)
    assert g_hi < 1.0 < g_lo, (g_hi, g_lo)
    assert g_hi == 0.60 and g_lo == 1.50
    n += 2

    # 7 烦的人夸她，她不信
    assert gate(c4, "讨厌", "praised", now=T) == 0.50
    n += 1

    # 8 日子久了账往中间回，但不会自己翻正负
    c5 = _mem()
    for _ in range(5):
        bump(c5, "赵六", "affectionate", now=T)
    a = get(c5, "赵六", now=T)["warm"]
    b2 = get(c5, "赵六", now=T + 45 * 86400)["warm"]
    assert 0 < b2 < a, (a, b2)
    assert abs(b2 - a / 2) < 0.02, f"四十五天该回一半，回成了 {b2:.3f}"
    n += 2

    # 9 出口不许带脏字，也不许下结论式地骂人
    for who in ["张伟", "讨厌", "亲近"]:
        t = line(c4, who, now=T)
        for bad in ["傻逼", "废物", "垃圾", "去死"]:
            assert bad not in t
        n += 1

    return n


def _demo():
    c = _mem()
    T = 1000000.0
    for _ in range(5):
        bump(c, "张伟", "affectionate", now=T)
    bump(c, "张伟", "forgotten", now=T)
    for _ in range(6):
        bump(c, "李四", "scolded", now=T)
    for who in ["张伟", "李四", "王五"]:
        d = get(c, who, now=T)
        print(f"{who}  顺眼 {d['warm']:+.2f}  信得过 {d['trust']:+.2f}")
        print("   ", line(c, who, now=T) or "（不认识）")
        print(f"    同一句挤兑，落到她身上 ×{gate(c, who, 'scolded', now=T):.2f}")


def _cli(argv):
    cmd = argv[0] if argv else "check"
    if cmd == "check":
        print(f"好恶层 {_check()} 项全通过")
        return 0
    if cmd == "demo":
        _demo()
        return 0
    if cmd == "show" and len(argv) > 1:
        c = sqlite3.connect("db/emotion.db")
        c.row_factory = sqlite3.Row
        d = get(c, argv[1])
        print(f"{argv[1]}  顺眼 {d['warm']:+.2f}  信得过 {d['trust']:+.2f}")
        print(" ", line(c, argv[1]) or "（不认识）")
        return 0
    if cmd == "bump" and len(argv) > 2:
        c = sqlite3.connect("db/emotion.db")
        c.row_factory = sqlite3.Row
        print(bump(c, argv[1], argv[2]))
        return 0
    print("用法：check | demo | show <人> | bump <人> <事件>")
    return 2


if __name__ == "__main__":
    import sys
    raise SystemExit(_cli(sys.argv[1:]))
