"""她自己：精力、想念、想不想说话。

这一层给的是一句话之外的东西——她今天有没有那个劲儿。前面所有模块都是
「他说了什么，她怎么应」，这一层是「没人跟她说话的时候，她自己在什么状态」。

三个量，各自零到一：

    精力 energy   按生物钟走，聊得久了往下掉，歇一会儿慢慢回来
    想念 miss     他多久没来了。时间自己长，他一开口就掉下去
    想不想说 urge 由上面两个加上关系亲近度、当下心情算出来

主动开口不再看配额，看 urge 够不够。一天说八次是因为她真想，三天不吭声
是因为她那几天没那个劲儿，两种都对。

还有一个只有这里能表达的状态：想而不能。想说话但累了，结果不是消失，
是回得短、拖、有一搭没一搭。这比干脆不理更像人。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
with open(ROOT / "config" / "emotion.json", "r", encoding="utf-8") as _f:
    CFG = json.load(_f)

I = CFG.get("inner", {})

# 一天里精力的大致走势：早起爬坡、午后塌一下、晚上最高、凌晨最低
def _energy_base(hour: int) -> float:
    if 0 <= hour < 6:
        return 0.22
    if 6 <= hour < 8:
        return 0.40
    if 8 <= hour < 10:
        return 0.62
    if 10 <= hour < 12:
        return 0.78
    if 12 <= hour < 14:
        return 0.52        # 午后那一阵
    if 14 <= hour < 17:
        return 0.72
    if 17 <= hour < 19:
        return 0.62
    if 19 <= hour < 23:
        return 0.82
    return 0.45


def ensure(conn) -> None:
    conn.executescript("""
    create table if not exists inner_state(
        persona text not null,
        scope text not null,
        energy real default 0.6,
        miss real default 0.2,
        at real default 0,
        turns integer default 0,
        primary key(persona, scope)
    );
    """)
    conn.commit()


def _row(conn, persona: str, scope: str, now: float):
    ensure(conn)
    r = conn.execute("select energy, miss, at, turns from inner_state "
                     "where persona=? and scope=?", (persona, scope)).fetchone()
    if r is None:
        hour = int(time.strftime("%H", time.localtime(now)))
        r = (_energy_base(hour), 0.20, now, 0)
        conn.execute("insert into inner_state(persona, scope, energy, miss, at, turns) "
                     "values (?,?,?,?,?,?)", (persona, scope, r[0], r[1], now, 0))
        conn.commit()
    return list(r)


def tick(conn, persona: str, scope: str, now: float | None = None,
         state: dict | None = None) -> dict:
    """按流逝的时间把状态推到此刻，再算想不想说。"""
    t = now or time.time()
    energy, miss, at, turns = _row(conn, persona, scope, t)
    hours = max(0.0, (t - at) / 3600.0)
    hour = int(time.strftime("%H", time.localtime(t)))
    base = _energy_base(hour)

    # 精力：往当时的基线靠，歇够了就回到基线
    recover = I.get("energy_recover_per_hour", 0.15)
    energy = min(1.0, max(0.05, energy + (base - energy) * min(1.0, recover * hours * 3)))
    # 想念：时间自己长，十小时差不多长满
    miss = min(1.0, miss + I.get("miss_per_hour", 0.10) * hours)
    # 太久了精力会被耗掉一点（熬夜等消息这种事）
    if hours > 12:      # 等太久会把人熬掉一点，但有上限，别把精力算穿
        energy = max(0.05, energy - min(0.08, 0.01 * (hours - 12)))

    conn.execute("update inner_state set energy=?, miss=?, at=? where persona=? and scope=?",
                 (energy, miss, t, persona, scope))
    conn.commit()
    return _calc(energy, miss, state)


def _calc(energy: float, miss: float, state: dict | None) -> dict:
    w = I.get("weights", {})
    state = state or {}
    closeness = float(state.get("closeness", 0.5))
    joy = float(state.get("joy", 0.5))
    anger = float(state.get("anger", 0.3))
    sadness = float(state.get("sadness", 0.3))
    urge = (w.get("miss", 0.46) * miss
            + w.get("energy", 0.18) * energy
            + w.get("closeness", 0.20) * closeness
            + w.get("joy", 0.10) * joy
            - w.get("anger", 0.06) * anger
            - w.get("sadness", 0.04) * sadness)
    urge = max(0.0, min(1.0, urge))
    return {
        "energy": round(energy, 3),
        "miss": round(miss, 3),
        "urge": round(urge, 3),
        "label": label(energy, miss, urge),
    }


def label(energy: float, miss: float, urge: float) -> str:
    """给人看的一句话，宿主可以挂在界面上。"""
    if urge >= 0.70 and energy >= 0.45:
        return "很想说话，正等着"
    if urge >= 0.70 and energy < 0.45:
        return "想说话，但没什么力气"
    if urge >= 0.45 and energy < 0.35:
        return "有点想，只愿意说两句"
    if urge >= 0.45:
        return "还行，聊得起来"
    if miss >= 0.6:
        return "没等，忙自己的"
    return "自己的事做着呢"


def touched(conn, persona: str, scope: str, now: float | None = None,
            by: float = 0.72) -> None:
    """他来了：想念掉下去，精力被这一轮对话耗一点。"""
    t = now or time.time()
    energy, miss, at, turns = _row(conn, persona, scope, t)
    miss = miss * (1.0 - by)
    energy = max(0.05, energy - I.get("energy_per_turn", 0.015))
    conn.execute("update inner_state set energy=?, miss=?, at=?, turns=turns+1 "
                 "where persona=? and scope=?", (energy, miss, t, persona, scope))
    conn.commit()


def spoke(conn, persona: str, scope: str, now: float | None = None) -> None:
    """她主动说了一句：想念被安慰了一点，但也用掉一点力气。"""
    t = now or time.time()
    energy, miss, at, turns = _row(conn, persona, scope, t)
    miss = miss * 0.85
    energy = max(0.05, energy - I.get("energy_per_proactive", 0.03))
    conn.execute("update inner_state set energy=?, miss=?, at=? where persona=? and scope=?",
                 (energy, miss, t, persona, scope))
    conn.commit()


class Inner:
    """给 bridge 和主动层用的薄封装。"""

    def __init__(self, conn, persona: str = "yu"):
        self.conn = conn
        self.persona = persona
        ensure(conn)

    def tick(self, scope: str, state: dict | None = None, now: float | None = None) -> dict:
        return tick(self.conn, self.persona, scope, now, state)

    def touched(self, scope: str, now: float | None = None) -> None:
        touched(self.conn, self.persona, scope, now)

    def spoke(self, scope: str, now: float | None = None) -> None:
        spoke(self.conn, self.persona, scope, now)


# ------------------------------------------------------------------ 自测
def _midnight(now: float | None = None) -> float:
    """本地零点。用 UTC 算会把早上和晚上对调。"""
    lt = time.localtime(now or time.time())
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


def _mem():
    import sqlite3
    c = sqlite3.connect(":memory:", check_same_thread=False)
    ensure(c)
    return c


def cmd_demo() -> None:
    c = _mem()
    d = Inner(c, "yu")
    st = {"closeness": .7, "joy": .55, "anger": .2, "sadness": .2}
    day = _midnight()
    print("== 早上七点，刚睡醒 ==")
    print(d.tick("私聊", st, now=day + 7 * 3600))
    print("== 晚上九点，他一天没来 ==")
    print(d.tick("私聊", st, now=day + 21 * 3600))
    print("== 他回了一句之后 ==")
    d.touched("私聊", now=day + 21 * 3600 + 60)
    print(d.tick("私聊", st, now=day + 21 * 3600 + 120))
    print("== 凌晨三点，还想说话但没劲 ==")
    print(d.tick("私聊", st, now=day + 27 * 3600))


def cmd_check() -> int:
    ok, fail = 0, []

    def case(name, cond):
        nonlocal ok
        if cond:
            ok += 1
        else:
            fail.append(name)

    c = _mem(); d = Inner(c, "yu")
    st = {"closeness": .7, "joy": .55, "anger": .2, "sadness": .2}
    day = _midnight()

    e_morning = d.tick("a", st, now=day + 7 * 3600)["energy"]
    e_night = d.tick("a", st, now=day + 21 * 3600)["energy"]
    case("晚上比早上有劲", e_night > e_morning)

    m1 = d.tick("b", st, now=day + 10 * 3600)["miss"]
    m2 = d.tick("b", st, now=day + 20 * 3600)["miss"]
    case("越久没来越想", m2 > m1)

    before = d.tick("b", st, now=day + 22 * 3600)["miss"]
    d.touched("b", now=day + 22 * 3600)
    after = d.tick("b", st, now=day + 22 * 3600 + 60)["miss"]
    case("他来了想念就掉", after < before)

    d.tick("c", st, now=day + 15 * 3600)          # 下午说过话，之后一直没来
    late = d.tick("c", st, now=day + 27 * 3600)
    case("凌晨精力低", late["energy"] < 0.45)
    case("凌晨还惦记着", late["miss"] > 0.5)

    hot = d.tick("d", {"closeness": .9, "joy": .8, "anger": .1, "sadness": .1},
                 now=day + 21 * 3600)["urge"]
    cold = d.tick("e", {"closeness": .3, "joy": .3, "anger": .6, "sadness": .5},
                  now=day + 9 * 3600)["urge"]
    case("关系好心气足就想说", hot > cold)

    many = 0
    for i in range(40):     # 连着聊四十句，精力明显下滑
        d.touched("f", now=day + 21 * 3600 + i)
    many = d.tick("f", st, now=day + 21 * 3600 + 40)["energy"]
    case("聊久了会累", many < e_night)

    case("有状态描述", isinstance(d.tick("a", st, now=day + 21 * 3600)["label"], str))
    print(f"{ok}/{ok + len(fail)} 通过")
    for f in fail:
        print("  ✗", f)
    return 0 if not fail else 1


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "demo"
    if cmd == "demo":
        cmd_demo(); return 0
    if cmd == "check":
        return cmd_check()
    print(__doc__)
    return 2


if __name__ == "__main__":
    import sys
    raise SystemExit(main(sys.argv))
