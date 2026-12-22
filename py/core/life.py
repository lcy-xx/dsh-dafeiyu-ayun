"""生活线：她有自己的时间，不是随时待命的接口。

前面所有层都默认一件事——她此刻就在这儿，有空，回得动。真实的人不是。
她可能在课上、在食堂、在洗澡、在睡。这个模块只管三样：

    此刻在干嘛   activity，按钟点定，同一天同一段不来回变
    她是忙是闲   mode：睡 / 忙 / 闲
    该等她多久   hold 秒数，睡着的时段给一个数，让宿主晚点发

不存台词。这里只产出「处境」，话还是模型自己说。
"""

from __future__ import annotations

import json
import random
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
with open(ROOT / "config" / "emotion.json", "r", encoding="utf-8") as _f:
    CFG = json.load(_f)

L = CFG.get("life", {})

# 一天切成段。每段给几个候选，按「第几天 + 第几段」定种子挑一个，
# 所以同一天同一段是稳定的，换一天才换。
SLOTS = [
    (0, 6, "睡", ["睡得正沉", "迷迷糊糊翻了个身", "做梦呢"]),
    (6, 7, "起", ["刚醒，还没完全开机", "洗漱", "赖在床上不想起"]),
    (7, 8, "吃", ["在吃早饭", "赶着出门", "路上买了个包子"]),
    (8, 12, "忙", ["在上课", "在机房做作业", "被老师点名回答问题"]),
    (12, 13, "吃", ["在食堂吃饭", "排队打饭", "刚吃完往回走"]),
    (13, 14, "歇", ["趴桌上眯一会儿", "躺着刷手机", "在宿舍晃"]),
    (14, 17, "忙", ["在上课", "在图书馆", "赶作业"]),
    (17, 18, "歇", ["下课往回走", "在操场边坐着", "去超市"]),
    (18, 19, "吃", ["在吃晚饭", "食堂人太多，等位", "点了个外卖"]),
    (19, 22, "闲", ["躺着刷手机", "看剧", "洗澡", "在宿舍跟人聊天"]),
    (22, 23, "歇", ["洗漱", "准备睡了", "关灯躺着"]),
    (23, 24, "睡", ["躺床上刷手机", "刚睡着", "还没睡着，翻来覆去"]),
]

MODE_TEXT = {
    "睡": "被消息吵醒，脑子是糊的。",
    "忙": "手机在兜里，是抽空看一眼的。",
    "闲": "",
    "歇": "这会儿不赶时间。",
    "吃": "一手拿筷子，一手看手机。",
    "起": "人还没完全醒。",
}

# 这些事做着的时候回不了长话，标成忙
BUSY_ACTS = {"洗澡"}
SPECIAL = {"洗澡": "手是湿的，看消息很别扭。"}

SLEEP_MODES = ("睡",)


def ensure(conn) -> None:
    conn.executescript("""
    create table if not exists life_state(
        persona text not null,
        day text not null,
        slot integer not null,
        activity text not null,
        primary key(persona, day, slot)
    );
    """)
    conn.commit()


def _slot_of(hour: int) -> int:
    for i, (a, b, _, _) in enumerate(SLOTS):
        if a <= hour < b:
            return i
    return 0


def _pick(conn, persona: str, day: str, idx: int) -> str:
    """同一天同一段只挑一次，挑完记住，免得一会儿说在吃饭一会儿说在上课。"""
    ensure(conn)
    row = conn.execute(
        "select activity from life_state where persona=? and day=? and slot=?",
        (persona, day, idx)).fetchone()
    if row:
        return row[0]
    a, b, _, cands = SLOTS[idx]
    rnd = random.Random(f"{persona}-{day}-{idx}")
    act = rnd.choice(cands)
    conn.execute(
        "insert or replace into life_state(persona, day, slot, activity) values (?,?,?,?)",
        (persona, day, idx, act))
    conn.commit()
    return act


def now_activity(conn, persona: str = "yu", now: float | None = None) -> dict:
    t = now or time.time()
    lt = time.localtime(t)
    day = time.strftime("%Y-%m-%d", lt)
    idx = _slot_of(lt.tm_hour)
    a, b, mode, _ = SLOTS[idx]
    act = _pick(conn, persona, day, idx)
    if act in BUSY_ACTS:
        mode = "忙"

    hold = 0
    if mode in SLEEP_MODES:
        # 睡着时，让他等她醒；离起床还剩多少给个大概
        wake = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 7, 0, 0, 0, 0, -1))
        if wake <= t:
            wake += 86400
        hold = int(min(wake - t, 8 * 3600))

    return {
        "activity": act,
        "mode": mode,
        "hold": hold,
        "day": day,
        "slot": idx,
        "span": f"{a}:00-{b}:00",
        "hour": lt.tm_hour,
    }


def phase_text(life: dict) -> str:
    """给模型的一句处境说明。只说她在干嘛，不说她该怎么回。"""
    mode = life["mode"]
    act = life["activity"]
    head = SPECIAL.get(act) or MODE_TEXT.get(mode, "")
    if mode in SLEEP_MODES or act.startswith("在"):
        return f"你{act}。{head}"
    return f"你正在{act}。{head}"


def reply_hint(life: dict) -> str:
    """这一句该长该短、要不要先说一句「刚看到」。"""
    m = life["mode"]
    if m == "睡":
        return "这一句要短，最多十几个字，别解释，别道歉太多，醒了一半的样子。"
    if m == "忙":
        return "这一句短，一两句就够，可以说一句「刚看到」或者「等我一下」。"
    if m == "起":
        return "这一句短，有点懵，可以说还没醒透。"
    if m == "吃":
        return "可以提一句你在吃什么，一两句，别铺开。"
    return "有空，可以多说两句。"


def may_share(state: dict | None, relation: str = "owner") -> bool:
    """能不能顺口说一点自己的事。生人不说，亲近不够少说。"""
    if relation != "owner":
        return False
    st = state or {}
    closeness = float(st.get("closeness", 0.5))
    return closeness >= L.get("share_min_closeness", 0.35)


def share_text(state: dict | None, relation: str = "owner") -> str:
    if not may_share(state, relation):
        return ""
    return "这一句可以带一点你自己在干什么，半句就够，别写成汇报。"


def today_line(conn, persona: str = "yu", now: float | None = None) -> str:
    """她今天过成什么样。给她自己看，也给你看。"""
    t = now or time.time()
    lt = time.localtime(t)
    day = time.strftime("%Y-%m-%d", lt)
    ensure(conn)
    rows = conn.execute(
        "select slot, activity from life_state where persona=? and day=? order by slot",
        (persona, day)).fetchall()
    if not rows:
        return ""
    return " → ".join(r[1] for r in rows)


# ------------------------------------------------------------------ 自检
def _mem():
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure(conn)
    return conn


def check() -> int:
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
    lt = time.localtime()
    base = (lt.tm_year, lt.tm_mon, lt.tm_mday)

    def at(h):
        return time.mktime(base + (h, 0, 0, 0, 0, -1))

    night = now_activity(conn, "yu", at(3))
    case("凌晨在睡", night["mode"] == "睡")
    case("凌晨给等待时长", night["hold"] > 0)
    case("凌晨处境说得清", "睡" in night["activity"] or "梦" in night["activity"])

    morning = now_activity(conn, "yu", at(9))
    case("上午在忙", morning["mode"] == "忙")
    case("忙的时候不等待", morning["hold"] == 0)

    noon = now_activity(conn, "yu", at(12))
    case("中午在吃饭", noon["mode"] == "吃")

    # 晚上这一段固定成闲着，别让随机挑到洗澡影响判断
    day = time.strftime("%Y-%m-%d", time.localtime(at(20)))
    idx = _slot_of(20)
    conn.execute("insert or replace into life_state(persona,day,slot,activity) "
                 "values('yu',?,?,?)", (day, idx, "躺着刷手机"))
    conn.commit()
    eve = now_activity(conn, "yu", at(20))
    case("晚上是闲的", eve["mode"] == "闲")

    a1 = now_activity(conn, "yu", at(20))["activity"]
    a2 = now_activity(conn, "yu", at(21))["activity"]
    case("同一段不来回变", a1 == a2)

    case("处境文案不空", len(phase_text(eve)) > 6)
    case("睡着的话要短", "短" in reply_hint(night))
    case("忙的时候要短", "短" in reply_hint(morning))
    case("闲的时候能多说", "多说" in reply_hint(eve))

    case("生人不给自我表露", not may_share({"closeness": .9}, "stranger"))
    case("亲近不够不给", not may_share({"closeness": .2}, "owner"))
    case("够亲近才给", may_share({"closeness": .6}, "owner"))
    case("给了也只是一句", "半句" in share_text({"closeness": .6}, "owner"))

    line = today_line(conn, "yu", at(20))
    case("今天过得有记录", "→" in line)

    print(f"\n{ok}/{ok + fail} 通过")
    return 0 if fail == 0 else 1


def demo() -> None:
    conn = _mem()
    lt = time.localtime()
    base = (lt.tm_year, lt.tm_mon, lt.tm_mday)
    print("== 她这一天 ==")
    for h in (3, 7, 9, 12, 15, 18, 20, 23):
        t = time.mktime(base + (h, 0, 0, 0, 0, -1))
        lf = now_activity(conn, "yu", t)
        print(f"  {h:>2}点  {lf['activity']:<12} {lf['mode']}  "
              f"{'等 ' + str(lf['hold'] // 60) + ' 分钟' if lf['hold'] else ''}")
    print()
    print("== 你在半夜发消息，她的处境提示 ==")
    lf = now_activity(conn, "yu", time.mktime(base + (3, 0, 0, 0, 0, -1)))
    print("  " + phase_text(lf))
    print("  " + reply_hint(lf))
    print()
    print("== 她今天过成什么样 ==")
    print("  " + today_line(conn, "yu", time.mktime(base + (23, 0, 0, 0, 0, -1))))


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "check"
    if cmd == "check":
        return check()
    if cmd == "demo":
        demo()
        return 0
    print("用法：check | demo")
    return 2


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
