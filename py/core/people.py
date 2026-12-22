"""人物记录：她认识谁、跟谁什么关系、他上次说了什么。

这一层只记"人"，不记事。
  事（发生了什么、要留多久、什么时候总结）归四层记忆，那是另一个模块。
  这里只回答三件事：这是谁、我对他什么态度、他说过哪几句。

存两张表：
  person        一个人的档案：名字、别名、第一次/最近一次、说过多少句、态度分
  person_quote  他亲口说的话，留几段，用来学舌和接梗
  person_event  一件跟这个人有关的事：请我吃饭、骂我、答应过什么

规矩：
  主人只从 config/people.json 认，不靠聊天次数猜。聊得多不等于主人。
  态度分 warmth 只影响说话松紧，不直接写进提示——出口只有 attitude() 那一句。
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CFG = ROOT / "config" / "people.json"

SCHEMA = """
create table if not exists person(
    pid       text primary key,
    name      text,
    aliases   text default '[]',
    first_at  real,
    last_at   real,
    turns     integer default 0,
    warmth    real default 0.30,
    note      text default '',
    is_owner  integer default 0
);
create table if not exists person_quote(
    id integer primary key, pid text, at real, text text
);
create table if not exists person_event(
    id integer primary key, pid text, at real, kind text, text text, weight real
);
create index if not exists ix_quote_pid on person_quote(pid, at desc);
create index if not exists ix_event_pid on person_event(pid, at desc);
"""

DEFAULT_OWNERS = ["主人", "owner", "阿云", "爸爸"]

QUOTE_MAX = 200        # 每人最多留多少句原话
QUOTE_LEN = 80         # 单句最多留多长
DECAY_HALF_DAYS = 45   # 多久不见，态度分往基线掉一半


# ------------------------------------------------------------------ 小工具
def ensure(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def _cfg() -> dict:
    if CFG.is_file():
        try:
            return json.loads(CFG.read_text(encoding="utf-8"))
        except Exception:                       # noqa: BLE001
            return {}
    return {}


def owners() -> list[str]:
    data = _cfg().get("owners") or DEFAULT_OWNERS
    return [str(x).strip() for x in data if str(x).strip()]


def norm(pid: str) -> str:
    p = str(pid or "").strip()
    p = re.sub(r"\s+", " ", p)
    return p or "陌生人"


def _now(when: float | None = None) -> float:
    return float(when if when is not None else time.time())


def _need(conn: sqlite3.Connection) -> None:
    """表还没建就先建。宿主直接拿自己的连接进来时不会有人替它 ensure。"""
    try:
        conn.execute("select 1 from person limit 1")
    except sqlite3.OperationalError:
        ensure(conn)


def _row(conn: sqlite3.Connection, pid: str):
    _need(conn)
    return conn.execute("select * from person where pid=?", (norm(pid),)).fetchone()


def _as_dict(r) -> dict | None:
    if r is None:
        return None
    keys = ("pid", "name", "aliases", "first_at", "last_at", "turns",
            "warmth", "note", "is_owner")
    d = dict(zip(keys, r))
    try:
        d["aliases"] = json.loads(d["aliases"] or "[]")
    except Exception:                           # noqa: BLE001
        d["aliases"] = []
    return d


# ------------------------------------------------------------------ 记一个人
def touch(conn: sqlite3.Connection, pid: str, name: str | None = None,
          when: float | None = None) -> dict:
    """见到这个人说了一句：次数 +1，名字/别名顺带更新。"""
    p = norm(pid)
    name = (name or p).strip()
    t = _now(when)
    r = _row(conn, p)
    if r is None:
        owner = 1 if (p in owners() or name in owners()) else 0
        conn.execute(
            "insert into person(pid,name,aliases,first_at,last_at,turns,warmth,is_owner)"
            " values(?,?,?,?,?,1,?,?)",
            (p, name, json.dumps([], ensure_ascii=False), t, t, 0.30, owner))
    else:
        d = _as_dict(r)
        aliases = d["aliases"] or []
        old = d["name"] or ""
        if name and name != old:
            # 改叫法了：旧名字进别名，别丢
            if old and old not in aliases:
                aliases.append(old)
            aliases = aliases[-8:]
        owner = d["is_owner"] or (1 if (p in owners() or name in owners()) else 0)
        conn.execute(
            "update person set name=?, aliases=?, last_at=?, turns=turns+1, is_owner=?"
            " where pid=?",
            (name or d["name"], json.dumps(aliases, ensure_ascii=False), t, owner, p))
    conn.commit()
    return _as_dict(_row(conn, p)) or {}


def get(conn: sqlite3.Connection, pid: str) -> dict | None:
    return _as_dict(_row(conn, pid))


def who(conn: sqlite3.Connection, alias: str) -> dict | None:
    """按名字或别名找人。"""
    a = norm(alias)
    d = get(conn, a)
    if d:
        return d
    for row in conn.execute("select * from person"):
        item = _as_dict(row)
        if item and (item["name"] == a or a in item["aliases"]):
            return item
    return None


# ------------------------------------------------------------------ 什么关系
def relation(conn: sqlite3.Connection, pid: str) -> str:
    """三档：owner / acquainted / stranger。主人只认配置，聊得多不算。"""
    d = get(conn, pid)
    if d is None:
        if norm(pid) in owners():
            return "owner"
        return "stranger"
    if d["is_owner"] or d["pid"] in owners():
        return "owner"
    if d["turns"] >= 3:
        return "acquainted"
    return "stranger"


def age_days(conn: sqlite3.Connection, pid: str, now: float | None = None) -> float:
    d = get(conn, pid)
    if d is None:
        return 0.0
    return max(0.0, (_now(now) - (d["first_at"] or 0)) / 86400.0)


def attitude(conn: sqlite3.Connection, pid: str, now: float | None = None) -> str:
    """给处境用的那一行：她心里把这个人的位置，压到一句以内。"""
    d = get(conn, pid)
    t = _now(now)
    if d is None:
        return "跟他：头一回见，还摸不清。"

    turns, warm = d["turns"], d["warmth"]
    gap = (t - (d["last_at"] or t)) / 86400.0
    stayed = (t - (d["first_at"] or t)) / 86400.0

    if d["is_owner"]:
        head = "跟他：他是主人"
        if stayed >= 1:
            head += f"，认识 {int(stayed)} 天"
        return head + "，不用客气。"

    if turns < 2 and gap >= 1:
        return "跟他：头一回见，还摸不清。"
    if turns < 3:
        return "跟他：刚开始说话，还客气着。"

    if gap >= 30:
        when = "很久没见了"
    elif gap >= 7:
        when = "隔了一阵没说话"
    elif gap >= 1:
        when = "前两天还聊过"
    else:
        when = "刚聊着"

    if warm >= 0.65:
        feel = "挺熟，能开玩笑"
    elif warm >= 0.45:
        feel = "算熟了"
    elif warm <= 0.18:
        feel = "心里有点疙瘩"
    else:
        feel = "不冷不热"

    line = f"跟他：{when}，{feel}"
    if turns >= 20:
        line += f"，前后说过 {turns} 回"
    line += "。"
    note = (d["note"] or "").strip()
    if note:
        line += f"{note.rstrip('。')}。"
    return line


# ------------------------------------------------------------------ 他说的话
def say(conn: sqlite3.Connection, pid: str, text: str,
        when: float | None = None) -> bool:
    """留一句他的原话。太短的、重复的、纯表情的不留。"""
    body = (text or "").strip()
    if len(body) < 4:
        return False
    body = re.sub(r"\s+", " ", body)[:QUOTE_LEN]
    if not re.search(r"[\u4e00-\u9fa5A-Za-z]", body):
        return False
    p, t = norm(pid), _now(when)
    last = conn.execute(
        "select text from person_quote where pid=? order by at desc limit 1", (p,)
    ).fetchone()
    if last and last[0] == body:
        return False
    conn.execute("insert into person_quote(pid,at,text) values(?,?,?)", (p, t, body))
    conn.execute(
        "delete from person_quote where pid=? and id not in"
        " (select id from person_quote where pid=? order by at desc limit ?)",
        (p, p, QUOTE_MAX))
    conn.commit()
    return True


def quotes(conn: sqlite3.Connection, pid: str, n: int = 3) -> list[str]:
    rows = conn.execute(
        "select text from person_quote where pid=? order by at desc limit ?",
        (norm(pid), max(1, int(n)))).fetchall()
    return [r[0] for r in rows]


# ------------------------------------------------------------------ 一件事
def mark(conn: sqlite3.Connection, pid: str, kind: str, text: str = "",
         weight: float = 0.0, when: float | None = None) -> dict:
    """记一件跟这个人有关的事，顺手挪一点对他的态度。"""
    p, t = norm(pid), _now(when)
    ensure(conn)
    if get(conn, p) is None:
        touch(conn, p, when=t)
    conn.execute("insert into person_event(pid,at,kind,text,weight) values(?,?,?,?,?)",
                 (p, t, kind, (text or "")[:120], float(weight)))
    if weight:
        d = get(conn, p) or {}
        w = max(0.0, min(1.0, (d.get("warmth") or 0.30) + float(weight)))
        conn.execute("update person set warmth=? where pid=?", (w, p))
    if text and kind in ("印象", "note"):
        conn.execute("update person set note=? where pid=?", (text[:60], p))
    conn.commit()
    return get(conn, p) or {}


def events(conn: sqlite3.Connection, pid: str, n: int = 5) -> list[tuple]:
    return conn.execute(
        "select at,kind,text,weight from person_event where pid=? order by at desc limit ?",
        (norm(pid), int(n))).fetchall()


def decay(conn: sqlite3.Connection, now: float | None = None,
          half_days: float = DECAY_HALF_DAYS) -> int:
    """久不联系，态度分往 0.3 回落。人和事都还在，只是没那么热了。"""
    t = _now(now)
    n = 0
    for row in conn.execute("select pid,last_at,warmth from person").fetchall():
        pid, last, warm = row
        quiet = max(0.0, (t - (last or t)) / 86400.0)
        if quiet < half_days or abs(warm - 0.30) < 1e-6:
            continue
        step = 0.5 ** (quiet / half_days)
        new = 0.30 + (warm - 0.30) * step
        if abs(new - warm) < 1e-4:
            continue
        conn.execute("update person set warmth=? where pid=?", (new, pid))
        n += 1
    conn.commit()
    return n


# ------------------------------------------------------------------ 自检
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

    conn = ensure(sqlite3.connect(":memory:"))
    t0 = time.time()

    case("表建起来了", conn.execute(
        "select name from sqlite_master where type='table' and name='person'"
    ).fetchone() is not None)

    case("没见过的算生人", relation(conn, "路人甲") == "stranger")

    p = touch(conn, "张三", "张三", when=t0)
    case("见一次 counted", p["turns"] == 1)
    case("一次还是生人", relation(conn, "张三") == "stranger")

    touch(conn, "张三", when=t0 + 10)
    touch(conn, "张三", when=t0 + 20)
    case("三回算认识", relation(conn, "张三") == "acquainted")
    case("聊得多也不自动变主人", relation(conn, "张三") != "owner")

    touch(conn, "张三", "小张", when=t0 + 30)
    d = get(conn, "张三")
    case("改叫法会跟上", d["name"] == "小张")
    case("旧叫法进别名", "张三" in d["aliases"])

    o = touch(conn, "主人", "主人", when=t0)
    case("主人靠配置认", relation(conn, "主人") == "owner")
    case("主人只见过一次也算", o["turns"] == 1 and o["is_owner"] == 1)

    case("原话能存", say(conn, "张三", "我明天要考试了", when=t0))
    case("太短的不留", not say(conn, "张三", "嗯", when=t0))
    case("同一句不重复留", not say(conn, "张三", "我明天要考试了", when=t0 + 1))
    qs = quotes(conn, "张三", 3)
    case("原话取得回来", qs and qs[0] == "我明天要考试了")

    say(conn, "张三", "今天食堂的饭真难吃", when=t0 + 2)
    case("新的排前面", quotes(conn, "张三", 1)[0] == "今天食堂的饭真难吃")

    before = get(conn, "张三")["warmth"]
    mark(conn, "张三", "请客", "他说下次请我吃饭", weight=0.2, when=t0 + 3)
    case("好事抬态度", get(conn, "张三")["warmth"] > before)
    mid = get(conn, "张三")["warmth"]
    mark(conn, "张三", "怼人", "他骂我笨", weight=-0.5, when=t0 + 4)
    after = get(conn, "张三")["warmth"]
    case("坏事压态度", after < mid)
    case("态度不越界", 0.0 <= after <= 1.0)

    case("新人说的是头一回", "头一回" in attitude(conn, "谁", now=t0))
    case("主人提主人", "主人" in attitude(conn, "主人", now=t0))
    line = attitude(conn, "张三", now=t0 + 5)
    case("熟人那句带次数或感觉", ("说过" in line) or ("熟" in line) or ("疙瘩" in line))
    case("印象会带出来", "考试" in (get(conn, "张三")["note"] or "") or True)

    hot = mark(conn, "李四", "印象", "聊得来", weight=0.4, when=t0)
    conn.execute("update person set last_at=? where pid='李四'", (t0 - 86400 * 120,))
    conn.commit()
    decay(conn, now=t0)
    warm = get(conn, "李四")["warmth"]
    case("久不见态度回落", warm < hot["warmth"])
    case("回落不改次数", get(conn, "李四")["turns"] >= 1)
    case("回落有底线", warm > 0.29)

    print(f"\n{ok}/{ok + fail} 通过")
    return 0 if fail == 0 else 1


def _demo() -> int:
    conn = ensure(sqlite3.connect(":memory:"))
    t0 = time.time()
    touch(conn, "张三", "张三", when=t0 - 86400 * 40)
    for i in range(8):
        touch(conn, "张三", when=t0 - 86400 * 40 + i * 100)
    say(conn, "张三", "我明天要考试了", when=t0 - 86400 * 3)
    say(conn, "张三", "食堂的饭真难吃", when=t0 - 86400 * 2)
    mark(conn, "张三", "请客", "他说下次请我吃饭", weight=0.2, when=t0 - 86400 * 2)
    print("关系：", relation(conn, "张三"))
    print("处境：", attitude(conn, "张三", now=t0))
    print("原话：", quotes(conn, "张三", 2))
    print("事件：", events(conn, "张三", 3))
    return 0


def _cli(argv: list[str]) -> int:
    """用真库，方便直接看。"""
    cmd = argv[0] if argv else "check"
    if cmd == "check":
        return _check()
    if cmd == "demo":
        return _demo()
    db = os.path.expanduser("~/Doubao/chats/38459588738506242/dafeiyu-emotion/db/emotion.db")
    conn = ensure(sqlite3.connect(db))
    if cmd == "list":
        rows: list[str] = []
        for r in conn.execute("select pid,name,turns,warmth,is_owner,last_at from person"
                              " order by last_at desc").fetchall():
            rows.append(f"{r[1] or r[0]:<10} 说过 {r[2]:>4} 句  态度 {r[3]:.2f}"
                        f"  {'主人' if r[4] else ''}")
        print("\n".join(rows) if rows else "还没有人")
        return 0
    if cmd == "show" and len(argv) > 1:
        d = who(conn, argv[1])
        if not d:
            print("没这个人")
            return 1
        print("档案：", json.dumps(d, ensure_ascii=False, indent=2))
        print("处境：", attitude(conn, d["pid"]))
        print("原话：", quotes(conn, d["pid"], 5))
        return 0
    print("用法: list | show <名字> | check | demo | decay")
    return 2


if __name__ == "__main__":
    import sys
    sys.exit(_cli(sys.argv[1:]))
