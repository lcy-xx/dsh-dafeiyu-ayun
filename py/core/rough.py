"""白话：话松一点，糙一点。

这一层管的是「她说话像不像一个懒得把话说圆的人」，不管她说什么内容。

三档力道锁的是句子松到什么程度，不是给一张能查着用的词表。
查表取词最人机——牛逼、逆天、麻了、神了这些是表态词，只装情绪不装信息，
一个人学别人说话，头一样学会的就是这些词，所以一听就假。

真正不像人机的糙靠两件事：
  结构  句子不说完、连接词全砍、语气词垫着——这是要求，不是台词
  口音  她底子是河南的，偶尔带一个「中」「咋」「弄啥嘞」，比十个热词都像人

出口只给观察，不给规矩：写「这会儿话是散的」，不写「你必须说短句」。
档位跟着关系、累不累、场合走；正经场合一律收到最低。
"""

from __future__ import annotations

import random
import sqlite3
import time

SCHEMA = """
create table if not exists rough(
    pid       text primary key,
    last_accent text default '',
    last_tier text default '',
    given     integer default 0,
    last_at   real,
    swear_at  real default 0
);
"""

# 三档：只说句子长什么样，一个可用词都不给
TIERS = [
    ("低", 0.00, 0.34,
     "这会儿话按最省的说：两个字能说完的，别凑成一句。省掉的都是自己的。"),
    ("中", 0.34, 0.67,
     "这会儿说话是散的：一句说到一半就断，中间垫个「就」「反正」「那」再接上，"
     "别把一个长句一路捋到底。"),
    ("高", 0.67, 1.01,
     "这会儿话说不圆：想到哪说到哪，说到一半自己打断自己，改口重来也不丢人。"),
]

# 口音：是音色，不是台词。给几个底色词，但十句里带一个就够
ACCENT = ["中", "咋", "弄啥嘞", "得劲", "恁", "啥时候", "中不中", "不孬"]
ACCENT_LINE = ("口音别藏：中、咋、弄啥嘞、得劲、恁、啥时候，十句里带一个就够，"
               "带多了像表演。")

# 自检用：这些词一旦出现在出口里就说明退化成查表了
BANNED = ["牛逼", "逆天", "麻了", "神了", "人才", "笑死", "绝了",
          "yyds", "666", "绷不住", "卧槽", "我焯"]
# 也不能变成规矩：这一层从头到尾只给观察
RULE_WORDS = ["你必须", "不许", "一定要", "禁止", "务必", "应该"]

# 骂事：真人有情绪就是会蹦脏的，一直不蹦才是装的。
# 但骂的是事，不是人——骂事是情绪，骂人没教养，这两样混一块就掉价。
SWEAR = ["啧", "切", "哎哟我去", "我服了", "这什么破事", "真他妈", "我靠"]
SWEAR_LINE = ("这会儿能骂事：啧、切、我服了、这什么破事、真他妈、我靠，"
              "就这几个，别往上加。骂的得是事不是人——骂事是情绪，骂人没教养。"
              "十句带一句，别每句都挂，挂多了比不说还假。")
BLOW_ANGER = 0.55        # 气到这数才够格
BLOW_IRRIT = 0.60        # 或者烦到这数
SWEAR_COOL = 1800        # 半小时最多一次，不然成了骂人机器
# 这些是骂人的，一个都不许出现在她嘴里
SWEAR_BAN = ["傻逼", "废物", "垃圾人", "蠢货", "去死", "滚出去", "有病吧你", "脑子有病"]

ACCENT_P = 0.40          # 够松的时候，多大概率提一句口音
ACCENT_MIN = 0.55        # 低于这个档位不提口音，生人面前藏口音


def ensure(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def _need(conn):
    try:
        conn.execute("select 1 from rough limit 1")
    except sqlite3.OperationalError:
        ensure(conn)


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def level(state: dict | None = None, serious: bool = False,
          close: float | None = None, relation: str = "auto") -> float:
    """松紧 0 到 1。越熟越松，越累越烦越松，正经场合一律归零。

    参数
      state     情绪状态，用 closeness / irritability / sadness / melancholy / joy
      serious   这会儿是不是正经事（对账、说病、办手续）
      close     没有 state 时直接给亲密度
      relation  owner 是主人，stranger 是生人
    """
    if serious:
        return 0.0
    s = state or {}
    c = s.get("closeness")
    if c is None:
        c = close if close is not None else 0.30
    lv = 0.24 + 0.48 * _clamp(c)
    # 情绪只在超过基线 0.30 之后才算——不然人人一开局就是「中」，三档就废了
    for key, w in (("irritability", 0.30), ("sadness", 0.24),
                   ("melancholy", 0.20), ("joy", 0.16)):
        lv += w * max(0.0, _clamp(s.get(key, 0.30)) - 0.30)
    if relation == "stranger":
        lv -= 0.12        # 生人面前不松，话太糙像没教养
    return _clamp(lv)


def blow(state: dict | None = None) -> bool:
    """够不够格骂事。只看情绪，不看关系——气头上的人不分熟不熟。"""
    s = state or {}
    return (_clamp(s.get("anger", 0.30)) >= BLOW_ANGER
            or _clamp(s.get("irritability", 0.30)) >= BLOW_IRRIT)


def blow_line(conn=None, state: dict | None = None, pid: str = "默认",
              serious: bool = False, now: float | None = None) -> str:
    """骂事那一档。没到火候、刚骂过、正经场合，都给空。"""
    if serious or not blow(state):
        return ""
    t = time.time() if now is None else now
    if conn is not None:
        row = _row(conn, pid)
        last = (row["swear_at"] if row else 0) or 0
        if last and t - last < SWEAR_COOL:
            return ""
        _need(conn)
        conn.execute("insert into rough(pid,swear_at) values(?,?)"
                     " on conflict(pid) do update set swear_at=?",
                     (str(pid or "默认"), t, t))
        conn.commit()
    return SWEAR_LINE


def tier(lv: float) -> tuple:
    """档位名和那句话。"""
    lv = _clamp(lv)
    for name, lo, hi, text in TIERS:
        if lo <= lv < hi:
            return name, text
    return TIERS[-1][0], TIERS[-1][3]


def _row(conn, pid):
    _need(conn)
    return conn.execute("select * from rough where pid=?",
                        (str(pid or "默认"),)).fetchone()


def _save(conn, pid, accent, tname, t):
    _need(conn)
    conn.execute(
        "insert into rough(pid,last_accent,last_tier,given,last_at) values(?,?,?,1,?)"
        " on conflict(pid) do update set last_accent=?, last_tier=?, given=given+1, last_at=?",
        (str(pid or "默认"), accent, tname, t, accent, tname, t))
    conn.commit()


def tone(conn=None, state: dict | None = None, serious: bool = False,
         pid: str = "默认", relation: str = "auto",
         rng: random.Random | None = None, now: float | None = None) -> str:
    """给一句。正经场合给空——那会儿她不该贫。"""
    if serious:
        return ""
    lv = level(state, serious=False, relation=relation)
    name, text = tier(lv)
    out = text

    # 口音只在够松的时候提，而且不连着提（不然就成了方言表演）
    if conn is not None and lv >= ACCENT_MIN:
        r = rng or random
        row = _row(conn, pid)
        last = (row["last_accent"] if row else "") or ""
        if r.random() < ACCENT_P:
            words = [w for w in ACCENT if w != last] or ACCENT
            out = out + ACCENT_LINE
            _save(conn, pid, r.choice(words), name, now or time.time())
            return out
    return out


def accent_words() -> list:
    return list(ACCENT)


def tiers() -> list:
    return [{"name": n, "lo": lo, "hi": hi, "text": t} for n, lo, hi, t in TIERS]


# ------------------------------------------------------------------ 自检
def _mem():
    from . import emotion
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    emotion._migrate(conn)
    ensure(conn)
    return conn


def _check() -> int:
    n = 0
    r = random.Random(7)
    conn = _mem()

    # 1 三档互不相同
    seen = set()
    for name, lo, hi, text in TIERS:
        seen.add(text)
        assert len(text) < 90, f"{name} 档太长"
        n += 1
    assert len(seen) == 3, "三档文本有重复"
    n += 1

    # 2 正经场合一律闭嘴
    assert tone(conn, state={"closeness": 0.9}, serious=True) == ""
    assert level(serious=True) == 0.0
    n += 2

    # 3 越熟越松，单调
    prev = -1.0
    for c in [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]:
        lv = level({}, close=c)
        assert lv >= prev, f"closeness={c} 时档位反了"
        prev = lv
        n += 1

    # 4 累了烦了会松一点
    base = level({"closeness": 0.5})
    assert level({"closeness": 0.5, "irritability": 0.8}) > base
    assert level({"closeness": 0.5, "sadness": 0.8}) > base
    n += 2

    # 5 生人面前收着
    assert level({"closeness": 0.5}, relation="stranger") < level({"closeness": 0.5})
    n += 1

    # 6 出口里不许出现表态词（一出现就说明退化成查表了）
    for st in [{"closeness": 0.2}, {"closeness": 0.5}, {"closeness": 0.9}]:
        for _ in range(20):
            t = tone(conn, state=st, rng=r)
            for w in BANNED:
                assert w not in t, f"出口里出现了 {w}"
            n += 1

    # 7 也不许写成规矩
    for st in [{"closeness": 0.2}, {"closeness": 0.9}]:
        t = tone(conn, state=st, rng=r)
        for w in RULE_WORDS:
            assert w not in t, f"写成规矩了：{w}"
        n += 1

    # 8 档位在区间里对得上
    for name, lo, hi, text in TIERS:
        mid = (lo + min(hi, 1.0)) / 2
        got, _ = tier(mid)
        assert got == name, f"{mid} 该是 {name}，算出来是 {got}"
        n += 1

    # 9 口音不连着同一句，且生人面前不提
    conn2 = _mem()
    hits = 0
    for i in range(30):
        t = tone(conn2, state={"closeness": 0.9}, rng=random.Random(i))
        if "口音别藏" in t:
            hits += 1
    assert hits > 0, "够松的时候一次口音都没提"
    n += 1
    assert "口音别藏" not in tone(conn, state={"closeness": 0.1}, rng=r), "生人面前提口音了"
    n += 1

    # 10 骂事：没到火候不给
    c3 = _mem()
    assert blow_line(c3, state={"anger": 0.3}, now=1000) == ""
    assert blow_line(c3, state={"anger": 0.9}, serious=True, now=1000) == ""
    n += 2

    # 11 骂事：气够了给，而且半小时内只给一次
    c4 = _mem()
    first = blow_line(c4, state={"anger": 0.9}, now=1000)
    assert first, "气头上了还不让骂一句"
    n += 1
    assert blow_line(c4, state={"anger": 0.9}, now=1000 + 60) == "", "一分钟内又骂了一次"
    n += 1
    assert blow_line(c4, state={"anger": 0.9}, now=1000 + SWEAR_COOL + 1), "过了冷却还不给"
    n += 1

    # 12 骂事：骂的是事，不是人
    for w in SWEAR_BAN:
        assert w not in SWEAR_LINE, f"出口提示里带了骂人的词：{w}"
    assert "不是人" in SWEAR_LINE, "没写清骂事不骂人"
    n += 1

    return n


def _demo():
    for state in [{"closeness": 0.1}, {"closeness": 0.5}, {"closeness": 0.9}]:
        lv = level(state)
        name, _ = tier(lv)
        print(f"closeness={state['closeness']}  松紧={lv:.2f}  档={name}")
        print("  " + tone(_mem(), state=state, rng=random.Random(1)))


def _cli(argv):
    cmd = argv[0] if argv else "check"
    if cmd == "check":
        n = _check()
        print(f"白话层 {n} 项全通过")
        return 0
    if cmd == "demo":
        _demo()
        return 0
    if cmd == "level":
        print(f"{level({}, close=float(argv[1])):.2f}" if len(argv) > 1 else level({}))
        return 0
    print("用法：check | demo | level <亲密度>")
    return 2


if __name__ == "__main__":
    import sys
    raise SystemExit(_cli(sys.argv[1:]))
