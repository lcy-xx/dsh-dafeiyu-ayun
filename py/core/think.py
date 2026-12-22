"""她自己的念头：没人跟她说话的时候，她也在想点东西。

前面几层都是「回应」。这一层补的是「起念」——她自己攒下一件惦记的事，
过一阵拿出来，成了开口的由头。区别在于：由头池里那些事都是主人说过的，
这一层里的事是她自己长出来的。

仍然不存台词。这里只在两个位置动手：
    起念  出一段提示，让模型自己写一句「我现在在想什么」
    落地  把那句存进 thoughts，给个到期时间

用法：

    from core import think as T
    if T.need(conn, "yu", state):
        r = T.think(conn, "yu", state)      # r["prompt"] 丢给模型
        T.remember(conn, "yu", r["subject"], 模型写回来的那一句, r["kind"])
"""

from __future__ import annotations

import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
with open(ROOT / "config" / "emotion.json", "r", encoding="utf-8") as _f:
    CFG = json.load(_f)

C = CFG.get("think", {})

KINDS = ("惦记", "好奇", "琢磨")

# 到期之后能活多久；过期就作废，不许翻旧账
TTL_MIN = {"惦记": 720, "好奇": 1440, "琢磨": 240}

# 起念的间隔：两次之间至少隔这么久，别让她一天到晚在内耗
GAP_HOURS = C.get("gap_hours", 3.0)


def ensure(conn) -> None:
    conn.executescript("""
    create table if not exists thoughts(
        id integer primary key autoincrement,
        persona text not null,
        kind text not null,
        subject text,
        text text not null,
        born real not null,
        due real not null,
        expire real not null,
        used integer default 0
    );
    create table if not exists think_state(
        persona text primary key,
        last_think real default 0,
        count integer default 0
    );
    """)
    conn.commit()


def _now() -> float:
    return time.time()


def _hour() -> int:
    return time.localtime().hour


# ------------------------------------------------------------------ 该不该想
def need(conn, persona: str = "yu", state: dict | None = None,
         now: float | None = None) -> bool:
    """闲下来、脑子没糊、隔够久了，才会自己想起点事。"""
    ensure(conn)
    t = now or _now()
    row = conn.execute("select last_think from think_state where persona=?",
                       (persona,)).fetchone()
    last = row[0] if row else 0.0
    if t - last < GAP_HOURS * 3600:
        return False
    st = state or {}
    energy = float(st.get("energy", 0.6))
    if energy < 0.22:          # 太累了不想事
        return False
    h = time.localtime(t).tm_hour
    if h < 7 or h > 23:        # 半夜不内耗
        return False
    return True


# ------------------------------------------------------------------ 起念
def _material(conn, persona: str, now: float) -> dict:
    """给她一点原料：最近的情绪、他提过的词、眼下的时辰。"""
    out = {"mood": "", "words": [], "hour": time.localtime(now).tm_hour, "recent": []}
    try:
        row = conn.execute(
            "select anger, sadness, joy, closeness, satisfaction from emotion_state "
            "where persona=? order by rowid desc limit 1", (persona,)).fetchone()
        if row:
            names = [("火气", row[0]), ("难过", row[1]), ("快活", row[2]),
                     ("亲近", row[3]), ("满足", row[4])]
            top = max(names, key=lambda x: x[1])
            out["mood"] = f"{top[0]} {top[1]:.2f}"
    except Exception:
        pass
    try:
        rows = conn.execute(
            "select distinct subject from proactive_cue where persona=? and closed=0 "
            "and subject is not null limit 8", (persona,)).fetchall()
        out["words"] = [r[0] for r in rows if r[0]]
    except Exception:
        pass
    try:
        rows = conn.execute(
            "select text from thoughts where persona=? and used=0 order by born desc limit 3",
            (persona,)).fetchall()
        out["recent"] = [r[0][:20] for r in rows]
    except Exception:
        pass
    return out


def think(conn, persona: str = "yu", state: dict | None = None,
          now: float | None = None) -> dict:
    """出一段提示。不给她句子，只给她此刻的处境和三条方向。"""
    ensure(conn)
    t = now or _now()
    m = _material(conn, persona, t)
    h = m["hour"]
    if h < 10:
        slot = "上午"
    elif h < 14:
        slot = "中午"
    elif h < 18:
        slot = "下午"
    elif h < 23:
        slot = "晚上"
    else:
        slot = "深夜"

    bits = [f"现在是{slot}。"]
    if m["mood"]:
        bits.append(f"你身上最重的那股是{m['mood']}。")
    if m["words"]:
        bits.append("手边还挂着这些事：" + "、".join(m["words"][:4]) + "。")
    if m["recent"]:
        bits.append("刚才脑子里有过：" + "；".join(m["recent"]) + "。")

    prompt = (
        "\n".join(bits)
        + "\n没人跟你说话，这会儿是你自己的时间。想一件你自己的事，写一句。\n"
        "三种方向挑一种，不要都写：\n"
        "  惦记——关于他的一件小事，不是什么正事，就是忽然想到。\n"
        "  好奇——你自己想知道的一件事，跟你眼下的处境有关。\n"
        "  琢磨——关于你自己的一点念头，可能是今天哪句话说得不太对。\n"
        "要求：一句话，二十字以内，用你自己的口气，别总结别抒情。"
        "不要写成待办事项，不要提到「我该」「需要」「记得」。"
    )

    conn.execute(
        "insert into think_state(persona, last_think, count) values(?,?,1) "
        "on conflict(persona) do update set last_think=?, count=count+1",
        (persona, t, t))
    conn.commit()
    return {"prompt": prompt, "slot": slot, "mood": m["mood"], "words": m["words"]}


# ------------------------------------------------------------------ 落地
def remember(conn, persona: str, subject: str, text: str,
             kind: str = "惦记", now: float | None = None) -> int:
    """把模型写回来的那一句存下。太长的、像台词的、像待办的，直接不收。"""
    ensure(conn)
    t = now or _now()
    s = (text or "").strip().strip("。！？…\"'")
    if not s or len(s) > 40:
        return 0
    if kind not in KINDS:
        kind = "惦记"
    # 先晾一阵子，别刚想完就急着说；越沉的念头晾得越久
    wait = {"惦记": 2.0, "好奇": 4.0, "琢磨": 0.5}[kind] * 3600
    due = t + wait
    expire = due + TTL_MIN[kind] * 60.0
    cur = conn.execute(
        "insert into thoughts(persona, kind, subject, text, born, due, expire) "
        "values (?,?,?,?,?,?,?)",
        (persona, kind, subject, s, t, due, expire))
    conn.commit()
    return cur.lastrowid


def due(conn, persona: str = "yu", now: float | None = None) -> list:
    """到点、还没说过、没过期的念头。"""
    ensure(conn)
    t = now or _now()
    conn.execute("update thoughts set used=2 where used=0 and expire<=?", (t,))
    conn.commit()
    rows = conn.execute(
        "select id, kind, subject, text, due from thoughts "
        "where persona=? and used=0 and due<=? order by due",
        (persona, t)).fetchall()
    return [{"id": r[0], "kind": r[1], "subject": r[2], "text": r[3], "due": r[4]}
            for r in rows]


def take(conn, tid: int) -> dict | None:
    """拿走一条，标记已用。"""
    ensure(conn)
    row = conn.execute(
        "select id, kind, subject, text from thoughts where id=? and used=0",
        (tid,)).fetchone()
    if not row:
        return None
    conn.execute("update thoughts set used=1 where id=?", (tid,))
    conn.commit()
    return {"id": row[0], "kind": row[1], "subject": row[2], "text": row[3]}


def to_cue(conn, persona: str, tid: int, scope: str = "私聊:主人",
           now: float | None = None) -> dict | None:
    """把一条念头交给由头池，变成她开口的理由。

    now 要跟念头的时间基准一致，不然由头的有效期会从"现在"起算，
    一跨过 TTL 就被当成过期丢掉。
    """
    th = take(conn, tid)
    if th is None:
        return None
    from . import proactive as pro
    pro.spawn(conn, persona, scope, "挂念",
              text=f"你自己心里一直挂着这件事：{th['text']}。",
              subject=th["subject"] or th["text"][:8], weight=0.62,
              born=now)
    return th


def ledger(conn, persona: str = "yu", limit: int = 10) -> list:
    """她的念头账本，给主人看：她一天都在想什么。"""
    ensure(conn)
    rows = conn.execute(
        "select id, kind, text, born, due, used from thoughts where persona=? "
        "order by born desc limit ?", (persona, limit)).fetchall()
    return [{"id": r[0], "kind": r[1], "text": r[2], "born": r[3], "due": r[4],
             "state": {0: "待说", 1: "说过了", 2: "放过期了"}.get(r[5], r[5])}
            for r in rows]


# ------------------------------------------------------------------ 自检
def _mem():
    import sqlite3
    from . import emotion
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    emotion._migrate(conn)
    ensure(conn)
    return conn


def check() -> int:
    import time as _t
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
    lt = _t.localtime()
    noon = _t.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 14, 0, 0, 0, 0, -1))

    case("一开始就该想", need(conn, "yu", {"energy": .7}, now=noon))

    think(conn, "yu", {"energy": .7}, now=noon)
    case("刚想过就不想了", not need(conn, "yu", {"energy": .7}, now=noon + 60))
    case("隔开了会再想", need(conn, "yu", {"energy": .7}, now=noon + 4 * 3600))

    conn2 = _mem()
    case("太累不想事", not need(conn2, "yu", {"energy": .1}, now=noon))
    night = _t.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 2, 0, 0, 0, 0, -1))
    case("半夜不内耗", not need(conn2, "yu", {"energy": .7}, now=night))

    r = think(conn2, "yu", {"energy": .7}, now=noon)
    case("起念给提示不给句子", "写一句" in r["prompt"] and "惦记" in r["prompt"])

    case("空话不收", remember(conn2, "yu", "x", "", now=noon) == 0)
    case("太长不收", remember(conn2, "yu", "x", "一" * 60, now=noon) == 0)

    tid = remember(conn2, "yu", "答辩", "不知道他答辩过了没", "惦记", now=noon)
    case("正常念头能存", tid > 0)
    case("刚想过不到点", due(conn2, "yu", now=noon + 60) == [])
    case("晾够了就到点", len(due(conn2, "yu", now=noon + 3 * 3600)) == 1)

    got = due(conn2, "yu", now=noon + 3 * 3600)[0]
    case("念头原样拿出来", got["text"] == "不知道他答辩过了没")

    th = to_cue(conn2, "yu", got["id"], "私聊:主人", now=noon + 3 * 3600)
    case("能转成由头", th is not None)
    case("转完就不在待说里", due(conn2, "yu", now=noon + 3 * 3600) == [])

    from . import proactive as pro
    cue = pro.pick(conn2, "yu", "私聊:主人", now=noon + 3 * 3600)
    case("由头池里挑得到", cue is not None and cue["kind"] == "挂念")
    case("由头文案带那件事", "答辩" in (cue or {}).get("cue", ""))

    tid2 = remember(conn2, "yu", "y", "过一天就忘的事", "琢磨", now=noon)
    case("过期就作废", due(conn2, "yu", now=noon + 40 * 3600) == [])

    case("账本能看", len(ledger(conn2, "yu")) >= 2)

    print(f"\n{ok}/{ok + fail} 通过")
    return 0 if fail == 0 else 1


def demo() -> None:
    conn = _mem()
    import time as _t
    now = _t.time()
    print("== 她的念头账本 ==")
    for k, s, t in (("惦记", "答辩", "不知道他答辩过了没"),
                    ("好奇", "晚睡", "为什么一到晚上就这么精神"),
                    ("琢磨", "语气", "刚才那句是不是太硬了")):
        remember(conn, "yu", s, t, k, now=now - 4 * 3600)
    for row in ledger(conn, "yu"):
        print(f"  [{row['kind']}] {row['text']}  · {row['state']}")
    print()
    print("== 到点的念头 ==")
    for row in due(conn, "yu", now=now):
        print(f"  {row['text']} → 可以拿去当开口的理由")
    print()
    print("== 起念时给模型的提示 ==")
    print(think(conn, "yu", {"energy": .7})["prompt"])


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
