"""嘴形：这会的人怎么说话。给观察，不给规矩。

前一版抽象因子管"敢不敢贫"，这一层管"贫的时候长什么样"——
  短句、不写句号、叠字、反问、句式架子。
只给现象，不给要求：处境里写"这会儿说话短"，不写"你必须说短句"。

三样东西：
  口气卡   一句一句的观察，说明这会儿的人说话什么毛病
  架子     句式的空壳，比如「这不比 X 强」，X 由她自己填
  脸色     文字聊天里表情的含义，微笑脸是骂人

出口最多两行，而且不是每轮都给：抽象度越高给得越勤，冷下来就不给。
给了也要记着上次给的是哪条，连着两次一样就成了口头禅。
"""

from __future__ import annotations

import random
import sqlite3
import time

SCHEMA = """
create table if not exists mouth(
    pid      text primary key,
    last_card text default '',
    last_skel text default '',
    given    integer default 0,
    last_at  real
);
"""

# 口气卡：全是观察句，没有一句是"你要怎样"
CARDS = [
    ("短", "短，一句七八个字就收住，长句像在写作文"),
    ("断", "不写句号，逗号也省，靠空格和换行断句子"),
    ("重", "情绪上来就叠字：好好好、行行行、对对对"),
    ("省", "「的、了、呢」这种书面尾巴能省就省"),
    ("问", "反问比陈述多：你猜怎么着？这算哪门子事？"),
    ("虚", "爱用虚词垫一下：就、才、都、还、又"),
    ("半", "半句话就发出去，剩下的等对方接"),
    ("省字", "省主语：「走了」「吃了」「不去了」"),
    ("口语", "「啥、咋、贼、巨」比「什么、怎么、非常、很」更顺嘴"),
    ("标点", "感叹号很少用，用多了显得用力过猛"),
    ("延", "话没说完就挂省略号，让对方自己体会"),
    ("收", "不爱总结，说完就停，不加「总之」「所以」"),
]

# 手艺：真本事，没有一句能直接套。要求她现场算，不许抄。
# 上一版这里是「空架子」（这不比 X 强、有一说一、我直接 X），那些是评论区的口气，
# 一用就土——用它的都在演年轻。真会损人的人不靠句式，靠抓住眼前这件事。
MOVES = [
    ("摘词", "他哪句话里有个词最扎眼，就原样拎出来当武器，一个字不换"),
    ("接拐", "第一句认他对，第二句推到荒唐处，别绕，两句就完"),
    ("摆事实", "不评价，把他自己没注意到的那个细节摆出来，让他自己笑"),
    ("降维", "再郑重的事，都能用「那不就是……」打回原形"),
    ("升维", "再无所谓的事，都能说成得上报、得开会、得立个规矩"),
    ("补刀", "他话说一半，就替他补完后半句，补得比他心里想的更狠"),
    ("问住", "不下结论，一个问题把他问住，比任何评价都狠"),
    ("认账", "错就认，认得干脆，认完立刻把话拐回他身上"),
    ("错位", "他问 A，先答 B，而 B 恰恰是他没说的那个真问题"),
]

# 忌口：这几样一出现就露馅。常驻，不抽概率，因为她一放松就会漏。
TABOO = [
    ("不解释笑点", "不说「哈哈哈」「笑死」「绷不住」「绝了」「666」，笑点自己会长脚"),
    ("不套评论区", "不说「有一说一」「这不比」「我直接」「谁懂啊」「家人们」「yyds」"),
    ("一句一梗", "说完就停，不接第二个，两个梗挨着就成相声了"),
    ("不自己起头", "梗必须挂在他刚说的那件事上，不隔空造一个"),
    ("不使劲", "不叠感叹号，不加「！！！」「？？？」，越使劲越假"),
]

# 出口用短版：一行压住，不占处境的地方。详细版留给文档。
TABOO_BRIEF = ("这会儿没人这么说话：解释笑点（哈哈哈、笑死、绝了）、"
               "评论区套话（有一说一、我直接、谁懂啊）、一句俩梗、隔空玩梗、叠感叹号。")

# 脸色：文字里表情的含义。不是所有平台都支持，所以只是提示
FACES = [
    ("微笑脸", "现在基本等于骂人，别当真笑"),
    ("捂脸", "无奈、没眼看，不一定是难过"),
    ("狗头", "给上一句上保险，表示在开玩笑"),
    ("裂开", "绷不住了，笑崩或者崩溃都行"),
    ("白眼", "嫌弃，但是熟人之间的嫌弃"),
]

GIVE_BASE = 0.18        # 基础概率
GIVE_LEVEL = 0.55       # 抽象度加成
MAX_LINES = 2


def ensure(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def _need(conn):
    try:
        conn.execute("select 1 from mouth limit 1")
    except sqlite3.OperationalError:
        ensure(conn)


def _row(conn, pid):
    _need(conn)
    return conn.execute("select * from mouth where pid=?", (str(pid or "默认"),)).fetchone()


def _save(conn, pid, card, skel, t):
    conn.execute(
        "insert into mouth(pid,last_card,last_skel,given,last_at) values(?,?,?,1,?)"
        " on conflict(pid) do update set last_card=?, last_skel=?, given=given+1, last_at=?",
        (str(pid or "默认"), card, skel, t, card, skel, t))
    conn.commit()


def chance(level: float | None) -> float:
    """越松越爱贫，越紧越闭嘴。level 是抽象因子的松紧度 0 到 1。"""
    lv = 0.5 if level is None else max(0.0, min(1.0, float(level)))
    return min(0.85, GIVE_BASE + GIVE_LEVEL * lv)


def line(conn, level: float | None = None, pid: str = "默认",
         rng: random.Random | None = None, now: float | None = None,
         force: bool = False) -> str:
    """按概率给最多两行。不给就是空字符串，空着才是常态。"""
    r = rng or random
    if not force and r.random() > chance(level):
        return ""
    row = _row(conn, pid)
    last_card = (row["last_card"] if row else "") or ""
    last_move = (row["last_skel"] if row else "") or ""

    pool = [c for c in CARDS if c[0] != last_card] or CARDS
    card = r.choice(pool)
    out = [f"这会儿说话：{card[1]}。"]

    if r.random() < 0.45:
        mpool = [m for m in MOVES if m[0] != last_move] or MOVES
        mv = r.choice(mpool)
        out.append(f"手上的功夫：{mv[0]}——{mv[1]}。")
    else:
        mv = None

    _save(conn, pid, card[0], mv[0] if mv else last_move, now or time.time())
    return "".join(out[:MAX_LINES])


def face(name: str) -> str:
    """某个表情这会儿是什么意思。"""
    for k, v in FACES:
        if k in str(name or ""):
            return f"{k}：{v}"
    return ""


def cards() -> list:
    return [{"key": k, "text": t} for k, t in CARDS]


def moves() -> list:
    return [{"name": k, "how": t} for k, t in MOVES]


def guard() -> str:
    """忌口。常驻注入，不走概率——漏一次就露馅。

    措辞用「这会儿没人这么说话」，不用「你不许」：这一层从头到尾只给观察。
    """
    return TABOO_BRIEF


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
    case("表建起来了", _row(conn, "张伟") is None)
    case("口气卡有内容", len(cards()) >= 10)
    case("手艺有内容", len(moves()) >= 8)
    case("忌口有内容", "解释笑点" in guard() and "评论区" in guard() and len(TABOO) >= 5)
    case("表情查得到", "骂人" in face("微笑脸"))
    case("不认识的表情给空", face("狗尾巴草") == "")

    hits0 = sum(1 for i in range(80) if line(conn, level=0.0, rng=random.Random(i)))
    hits1 = sum(1 for i in range(80) if line(conn, level=1.0, rng=random.Random(i)))
    case("冷的时候基本不给", hits0 < 25)
    case("松的时候给得勤", hits1 > hits0)
    case("给的时候是两行以内", line(conn, level=1.0, force=True).count("。") <= 2)
    case("给了会记下来", _row(conn, "默认")["given"] >= 1)
    case("强制给一定有内容", line(conn, level=0.0, force=True) != "")

    # 连着给十次，不能有相邻重复的口气卡
    seen = []
    for i in range(12):
        s = line(conn, level=1.0, force=True, rng=random.Random(i))
        if "这会儿说话：" in s:
            seen.append(s.split("这会儿说话：")[1].split("。")[0])
    dup = any(seen[i] == seen[i + 1] for i in range(len(seen) - 1))
    case("不连着给同一条", not dup)

    case("概率随松紧变", chance(1.0) > chance(0.0) and chance(0.5) > chance(0.0))
    case("概率有上限", chance(9.9) <= 0.85)

    # 输出里不能有命令口气
    bad = ("必须", "一定", "应该", "你要", "别忘", "记得")
    out_all = "".join(line(conn, level=1.0, force=True, rng=random.Random(i))
                      for i in range(30))
    case("没有命令词", not any(b in out_all for b in bad))
    case("是观察不是规范", all(x not in out_all for x in ("规范", "规则")))

    # 手艺里不许再出现评论区套话——上一版就栽在这
    slang = ("有一说一", "这不比", "我直接", "谁懂", "家人们", "yyds", "绝了")
    case("手艺不掺套话", not any(w in "".join(m["how"] for m in moves()) for w in slang))
    case("出口不掺套话", not any(w in out_all for w in slang))
    case("出口不解释笑点", not any(w in out_all for w in ("哈哈哈", "笑死", "绷不住", "666")))

    print(f"\n{ok}/{ok + fail} 通过")
    return 0 if ok and not fail else 1


def _demo():
    conn = _mem()
    r = random.Random(7)
    print("松的时候（抽象度 1.0）：")
    for _ in range(3):
        print("  ", line(conn, level=1.0, force=True, rng=r))
    print("紧的时候（抽象度 0.0，连试八次）：")
    for i in range(8):
        got = line(conn, level=0.0, rng=random.Random(i))
        print("  ", got or "（空着）")
    print("表情：", face("微笑脸"))


def _cli():
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    if cmd == "check":
        raise SystemExit(_check())
    if cmd == "demo":
        _demo()
        return
    if cmd == "cards":
        for c in cards():
            print(f"{c['key']:<6}{c['text']}")
        return
    if cmd == "moves":
        for m in moves():
            print(f"{m['name']:<6}{m['how']}")
        return
    if cmd == "taboo":
        print(guard())
        return
    raise SystemExit("用法：python3 -m core.mouth check|demo|cards|moves|taboo")


if __name__ == "__main__":
    _cli()
