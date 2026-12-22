"""学梗：她听来的词、黑话、阴阳话术，攒成一本自己的小词本。

这一层只学"词"，不学知识。
  天气、新闻、百科这类归搜索层，那是另一个模块。
  这里只回答两件事：她最近听到什么词、这个词什么意思怎么用。

存两张表：
  term      一张词卡：词本身、一句解释、类型、例句、听过几次、用过几次、热度、状态
  unknown   听不懂的候选词：先记着，等有人给她解释，或者她自己去查

规矩：
  自动发现的只收有把握的（引号里的、网络缩写），普通词不硬抓，宁可漏。
  词卡不进提示当台词，只当一个可选池——提不提、用不用，是她自己那一轮的事。
  梗有寿命：不动就凉，凉透了退役归档，别拿着三年前的梗当新鲜。
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CFG = ROOT / "config" / "learn.json"

SCHEMA = """
create table if not exists term(
    id        integer primary key,
    term      text unique,
    meaning   text default '',
    tag       text default '杂',
    example   text default '',
    source    text default '聊天',
    first_at  real,
    last_at   real,
    uses      integer default 0,
    said      integer default 0,
    heat      real default 0.30,
    state     integer default 0
);
create table if not exists unknown(
    term      text primary key,
    first_at  real,
    last_at   real,
    hits      integer default 1,
    asked     integer default 0
);
create table if not exists kv(
    k text primary key,
    v text
);
create table if not exists topic(
    title   text primary key,
    summary text default '',
    src     text default '',
    hot     real default 0,
    first_at real,
    last_at real,
    used    integer default 0
);
create index if not exists ix_term_state on term(state, heat desc);
create index if not exists ix_topic_time on topic(last_at desc);
"""

TOPIC_DAYS = 7            # 热搜话题留七天，过了就是旧闻

TAGS = ["抽象", "阴阳", "怼人", "夸人", "缩写", "谐音", "杂"]

PROMOTE_HITS = 3          # 同一个词在不同消息里露三次，才算她听进去了
HEAT_UP = 0.06            # 每听一次涨多少
HEAT_DOWN = 0.02          # 每用一次掉多少（用滥了就不新鲜了）
COOL_DAYS = 30            # 这么久没动静，热度打七折
RETIRE_DAYS = 90          # 这么久没动静且有替代，退役
POOL_MAX = 3              # 处境里最多给几条
ASK_COOL = 86400.0        # 一天最多顺口问一次，问多了招人烦
SEARCH_COOL = 86400.0     # 自己查也一天最多一次
SEARCH_MAX = 3            # 最多留几条原文
SEARCH_URL = "https://so.toutiao.com/search?keyword={}"
SEARCH_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/120 Safari/537.36")

# 广告和不相干的：搜索结果里会混进来，宁可少留几条，别教错
SEARCH_AD = ("点击进入", "观赏", "大秀", "点com", "浏览器搜索", "下载APP",
             "领红包", "开户", "贷款", "客服电话", "推广")
SEARCH_NOISE = (".gov.cn", "新闻来源", "责任编辑", "打印内容", "发布时间",
                "字号", "上一篇", "下一篇")

# 搜到的得有一条像「在解释这个词」，否则宁可存空。防的是把不相干的新闻当解释收进来
EXPLAIN_HINT = ("网络用语", "梗", "意思是", "意为", "指", "表示", "出自", "源于",
                "流行语", "原指", "现指", "简称")

# 常见的、不该被当成梗的词。宁可漏，不要误收。
STOP = set("""
我们 你们 他们 她们 这个 那个 什么 怎么 为什么 可以 不是 没有 就是 知道 觉得
今天 明天 昨天 现在 时候 一个 一下 一样 这样 那样 自己 别人 大家 东西 事情
好的 是的 对啊 行吧 哈哈 呵呵 嗯嗯 收到 明白 懂了 真的 假的 有点 特别 非常
""".split())

# 常见英文词，不算梗（全小写缩写要靠这个筛）
EN_STOP = set("""
the and you for with that this have not are was were but his her its our your they
them then than what when where which who how why can could would should will just
from into about over more most some such only very much many also been being
ok okk yes no yeah nope lol pls thx btw im u ur rn dm
good bad nice cool fine well done here there now new old big small best great
work time life love hate like want need know think make take come look feel

""".split())

# 引号里的短串：这是最可靠的"他在说一个词"的信号
QUOTED = re.compile(r"[“\"'‘「『《](.{2,12}?)[”\"'’」』》]")
# 网络缩写：两到六个字母，前后不能连着别的字母（中文紧贴也算边界）
ABBR = re.compile(r"(?<![A-Za-z])([A-Za-z]{2,6}\d{0,2})(?![A-Za-z])")


def ensure(conn: sqlite3.Connection) -> sqlite3.Connection:
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def _need(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("select 1 from term limit 1")
    except sqlite3.OperationalError:
        ensure(conn)
    # 老库补列：生词本原来没有「问过没」这一栏
    try:
        conn.execute("select asked from unknown limit 1")
    except sqlite3.OperationalError:
        try:
            conn.execute("alter table unknown add column asked integer default 0")
            conn.commit()
        except sqlite3.OperationalError:
            pass


def _now(when: float | None = None) -> float:
    return float(when if when is not None else time.time())


def _cfg() -> dict:
    if CFG.is_file():
        try:
            return json.loads(CFG.read_text(encoding="utf-8"))
        except Exception:                       # noqa: BLE001
            return {}
    return {}


def norm(term: str) -> str:
    t = str(term or "").strip()
    t = re.sub(r"\s+", "", t)
    return t.lower() if t.isascii() else t


def _row(conn, term):
    _need(conn)
    return conn.execute("select * from term where term=?", (norm(term),)).fetchone()


def _as_dict(r):
    if r is None:
        return None
    keys = ("id", "term", "meaning", "tag", "example", "source",
            "first_at", "last_at", "uses", "said", "heat", "state")
    return dict(zip(keys, r))


# ------------------------------------------------------------------ 收词
def candidates(text: str) -> list[str]:
    """从一句里挑可能是"词"的东西。挑不到就返回空，不硬凑。"""
    body = str(text or "")
    out = []

    def add(w):
        w = norm(w)
        if not w or len(w) < 2 or len(w) > 12:
            return
        if w in STOP or w in out:
            return
        if w.isdigit():
            return
        out.append(w)

    for m in QUOTED.finditer(body):
        add(m.group(1))
    for m in ABBR.finditer(body):
        w = m.group(1)
        if any(c.isupper() for c in w) or re.search(r"\d", w):
            add(w)
        elif 3 <= len(w) <= 6 and w.lower() not in EN_STOP:
            add(w)
    return out[:6]


def hear(conn: sqlite3.Connection, text: str, when: float | None = None) -> list[str]:
    """听一句，把见过的词记一笔；没见过的进生词本。返回这一句里认得的词。"""
    _need(conn)
    t = _now(when)
    hit = []
    for w in candidates(text):
        r = _row(conn, w)
        if r is None:
            conn.execute(
                "insert into unknown(term,first_at,last_at,hits) values(?,?,?,1)"
                " on conflict(term) do update set last_at=?, hits=hits+1",
                (w, t, t, t))
            continue
        heat = min(1.0, (r["heat"] or 0.3) + HEAT_UP)
        conn.execute(
            "update term set last_at=?, uses=uses+1, heat=? where term=?",
            (t, heat, norm(w)))
        if r["state"] == 0 and (r["uses"] or 0) + 1 >= PROMOTE_HITS:
            conn.execute("update term set state=1 where term=?", (norm(w),))
        hit.append(w)
    conn.commit()
    return hit


def add(conn: sqlite3.Connection, term: str, meaning: str, tag: str = "杂",
        example: str = "", source: str = "聊天", when: float | None = None) -> dict:
    """教她一个词。同一个词重复教，更新解释，不重复开卡。"""
    _need(conn)
    w = norm(term)
    if not w or len(w) > 12:
        return {}
    if tag not in TAGS:
        tag = "杂"
    t = _now(when)
    r = _row(conn, w)
    if r is None:
        conn.execute(
            "insert into term(term,meaning,tag,example,source,first_at,last_at,"
            "uses,said,heat,state) values(?,?,?,?,?,?,?,1,0,0.5,1)",
            (w, str(meaning or "")[:120], tag, str(example or "")[:120], source, t, t))
    else:
        conn.execute(
            "update term set meaning=?, tag=?, example=?, source=?, last_at=?,"
            " heat=min(1.0, heat+0.1), state=1 where term=?",
            (str(meaning or r["meaning"])[:120], tag,
             str(example or r["example"])[:120], source, t, w))
    conn.execute("delete from unknown where term=?", (w,))
    conn.commit()
    return _as_dict(_row(conn, w)) or {}


def unknown_list(conn, limit: int = 20) -> list[dict]:
    """生词本：她听不懂、还没人解释的词。攒够次数就值得问一句。"""
    _need(conn)
    rows = conn.execute(
        "select term,first_at,last_at,hits from unknown order by hits desc, last_at desc"
        " limit ?", (limit,)).fetchall()
    return [{"term": r[0], "first_at": r[1], "last_at": r[2], "hits": r[3]}
            for r in rows]


# ------------------------------------------------------------------ 不懂就问
def _kv(conn, k: str, v=None):
    _need(conn)
    if v is None:
        r = conn.execute("select v from kv where k=?", (k,)).fetchone()
        return r[0] if r else None
    conn.execute("insert into kv(k,v) values(?,?) on conflict(k) do update set v=?",
                 (k, str(v), str(v)))
    conn.commit()
    return v


def pending(conn, now: float | None = None) -> str:
    """这会儿最该问的那个词。听过次数最多、还没问过的那个。"""
    t = _now(now)
    last = float(_kv(conn, "ask_at") or 0)
    if last and t - last < ASK_COOL:      # 从没问过就直接给，别让 0 卡住
        return ""
    r = conn.execute(
        "select term from unknown where asked=0 order by hits desc, last_at desc limit 1"
    ).fetchone()
    return r[0] if r else ""


def ask_line(conn, now: float | None = None, occasion: str = "") -> str:
    """不懂就问。给的是处境，不是台词，也不是每轮都有。

    张不了口就别问——真人也常常先跳过，回头自己查。所以这里给的是「可以问」，
    不是「必须问」。正经场合一次都不给，谈正事的时候问「这词啥意思」很烦人。
    """
    if occasion == "正经":
        return ""
    w = pending(conn, now)
    if not w:
        return ""
    conn.execute("update unknown set asked=1 where term=?", (w,))
    _kv(conn, "ask_at", _now(now))
    conn.commit()
    return f"有个词你没太懂：{w}。想问就顺口问一句，不想问就先跳过，别装懂。"


def from_search(conn, term: str, meaning: str, tag: str = "杂",
                when: float | None = None) -> dict:
    """自己查到的。查完存进词本，跟听来的一个待遇，来源记成「搜」。"""
    return add(conn, term, meaning, tag=tag, source="搜", when=when)


def _http(url: str, timeout: float = 15.0) -> str:
    """最朴素的一个 GET。只用标准库，宿主那边不用装任何东西。"""
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": SEARCH_UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


# 话题标签、@人、链接，这些混进解释里就是废话
_JUNK = re.compile(r"#[^\s#]{1,24}|@[^\s@]{1,24}|https?://\S+")
_HEAD = ("网络用语百科", "网络流行语百科", "网络热梗百科", "热梗百科", "百科")
_TITLE_BAD = ("揭秘", "盘点", "合集", "你绝对", "都知道", "了解一下",
              "先收藏", "TOP", "排行榜", "一文读懂")


def tidy(text: str) -> str:
    """把搜回来的东西洗成一句能说出口的解释。

    搜到的一半是标题：带话题标签、带作者名、带问号。这些不洗掉，
    她就会在聊天里念出「破防了，因为答案就是破防#谐音梗 #星宮雲」这种话。
    """
    t = _JUNK.sub("", str(text or ""))
    t = re.sub(r"\s+", " ", t).strip(" ／|·,，、")
    for h in _HEAD:
        if t.startswith(h):
            t = t[len(h):].lstrip("，,：: ")
            break
    t = re.sub(r"^\d{4}年走红的(网络)?(流行语|热梗|梗)", "", t).lstrip("，,：: ")
    t = re.sub(r"^(网络用语|网络流行语|网络热梗|热梗)[:：]", "", t).lstrip("，,：: ")
    m = re.match(r"(?:[^。！？!?]{6,90}[。！？!?]){1,2}", t)   # 最多两句，够了
    if m:
        t = m.group(0)
    return t.strip()


def pick(cands: list[str]) -> str:
    """从几条里挑最像「在解释这个词」的那一条。挑不出来就返回空。

    标题和解释的区别不在长度，在句式：解释会说「指、表示、意为、出自」，
    标题会说「揭秘、盘点、你绝对」。这一条是防教错的关键。
    """
    best, best_score = "", 0.0
    for i, x in enumerate(cands):
        sc = 3.0 * sum(1 for h in EXPLAIN_HINT if h in x)
        if "#" in x or "?" in x or "？" in x:
            sc -= 4
        if any(b in x for b in _TITLE_BAD):
            sc -= 5
        sc -= 0.1 * i
        if sc > best_score:
            best, best_score = x, sc
    return best if best_score > 0 else ""


def parse(page: str, n: int = SEARCH_MAX) -> list[str]:
    """从搜索页里挑几条像解释的原文。

    抽不到就返回空，绝不拿半截结果硬猜——教错一个词，比不认识这个词麻烦得多。
    """
    import html as _h
    out = []
    for m in re.finditer(r'role="text"[^>]*>(.*?)</div>', page, re.S):
        t = _h.unescape(re.sub(r"<[^>]+>", "", m.group(1)))
        t = re.sub(r"\s+", " ", t).strip()
        if not (18 <= len(t) <= 200):
            continue
        if any(a in t for a in SEARCH_AD) or any(x in t for x in SEARCH_NOISE):
            continue
        if t in out:
            continue
        out.append(t)
        if len(out) >= n:
            break
    return out


def lookup(conn, term: str, fetch=None, now: float | None = None,
           n: int = SEARCH_MAX) -> list[str]:
    """自己查一眼。查过的不再查，一天最多一次。

    fetch 可以换掉，自检的时候传一个假的，不真的发请求。
    """
    _need(conn)
    w = norm(term)
    if not w:
        return []
    # 已经认识的不查；查过一次的也不查
    r = _row(conn, w)
    if r is not None and r["source"] == "搜":
        return []
    t = _now(now)
    last = float(_kv(conn, "search_at") or 0)
    if last and t - last < SEARCH_COOL:
        return []
    get = fetch or _http
    try:
        # 光给词会跑去搜政策文件，加上「什么意思 梗」才按梗召回
        page = get(SEARCH_URL.format(urllib_quote(f"{w} 什么意思 梗")))
    except Exception:                       # noqa: BLE001
        return []                           # 网不通就当没查到，不该让整轮崩掉
    got = parse(page, n=n)
    if got:
        _kv(conn, "search_at", t)   # 只有真查到才占掉这一天的额度
    return got


def urllib_quote(s: str) -> str:
    from urllib.parse import quote
    return quote(s)


def learn_by_lookup(conn, term: str, fetch=None, tag: str = "杂",
                    now: float | None = None) -> dict:
    """查一眼，查到就存。存的是几条原文，不是替她编的解释——她自己看着提炼。"""
    got = lookup(conn, term, fetch=fetch, now=now)
    if not got:
        return {}
    # 先挑最像解释的那条，挑不出来就别学——教错比不认识麻烦得多
    best = pick(got)
    if not best:
        return {}
    brief = tidy(best)[:115]
    if len(brief) < 12:                   # 洗完剩不下东西，说明原来是标题
        return {}
    return from_search(conn, term, brief, tag=tag, when=now)


# ------------------------------------------------------------------ 用词
def pool(conn: sqlite3.Connection, tag: str | None = None,
         n: int = POOL_MAX, now: float | None = None) -> list[dict]:
    """这会儿能用的几条：在用的、不俗的、按热度排。tag 给了就优先这一类。"""
    _need(conn)
    rows = conn.execute(
        "select term,meaning,tag,example,heat,last_at,said,uses,source from term"
        " where state=1 and meaning!='' order by heat desc, last_at desc limit ?",
        (max(n * 5, 15),)).fetchall()
    out = []
    for r in rows:
        item = {"term": r[0], "meaning": r[1], "tag": r[2], "example": r[3],
                "heat": r[4], "last_at": r[5], "said": r[6], "uses": r[7],
                "source": r[8]}
        if tag and r[2] == tag:
            out.insert(0, item)
        else:
            out.append(item)
    return out[:n]


def line(conn: sqlite3.Connection, tag: str | None = None,
         n: int = POOL_MAX) -> str:
    """给处境用的那一行：她最近嘴里在听什么词。"""
    items = pool(conn, tag=tag, n=n)
    if not items:
        return ""

    def brief(term, meaning):
        m = str(meaning or "").strip()
        if m.startswith(term):                  # 「破防（破防，网络流行语…」这种重复不要
            m = m[len(term):].lstrip("，,、：: ")
        return f"{term}（{m}）" if m else term

    def fmt(rows):
        return "、".join(brief(i["term"], i["meaning"]) for i in rows)

    # 听来的和查来的不是一回事，口吻得分开：搜来的词端着「最近常听到」就穿帮了
    heard = [i for i in items if i.get("source") != "搜"]
    found = [i for i in items if i.get("source") == "搜"]
    bits = []
    if heard:
        bits.append("最近常听到：" + fmt(heard[:2]))
    if found:
        bits.append("你自己查过：" + fmt(found[:2]))
    return "；".join(bits) + "。"


def spoke(conn: sqlite3.Connection, term: str) -> None:
    """她说了一次这个词：用过就掉点热度，用滥了就不新鲜了。"""
    _need(conn)
    r = _row(conn, term)
    if r is None:
        return
    conn.execute(
        "update term set said=said+1, heat=max(0.05, heat-?) where term=?",
        (HEAT_DOWN, norm(term)))
    conn.commit()


# ------------------------------------------------------------------ 老化
def decay(conn: sqlite3.Connection, now: float | None = None) -> dict:
    """久没动静的词降温；凉透的退役，但不删——她还能想起来。"""
    _need(conn)
    t = _now(now)
    cooled = retired = 0
    for r in conn.execute("select term,heat,last_at,state from term where state=1").fetchall():
        gap = (t - (r[2] or t)) / 86400.0
        if gap >= COOL_DAYS:
            conn.execute("update term set heat=max(0.05, heat*0.7) where term=?", (r[0],))
            cooled += 1
        if gap >= RETIRE_DAYS and (r[1] or 0) * 0.7 < 0.40:
            conn.execute("update term set state=2 where term=?", (r[0],))
            retired += 1
    conn.commit()
    return {"cooled": cooled, "retired": retired}


# ------------------------------------------------------------------ 跟网速
def put_topic(conn, title: str, summary: str = "", src: str = "",
              hot: float = 0.0, now: float | None = None) -> bool:
    """存一条热搜话题。新的是 True，见过的只刷新时间。"""
    _need(conn)
    t = _clean_topic(title)
    if not t:
        return False
    tt = _now(now)
    old = conn.execute("select 1 from topic where title=?", (t,)).fetchone()
    if old:
        conn.execute("update topic set last_at=?, hot=max(hot,?) where title=?",
                     (tt, float(hot or 0), t))
        conn.commit()
        return False
    conn.execute(
        "insert into topic(title,summary,src,hot,first_at,last_at,used)"
        " values(?,?,?,?,?,?,0)",
        (t, str(summary or "")[:80], str(src or ""), float(hot or 0), tt, tt))
    conn.commit()
    return True


def _clean_topic(t: str) -> str:
    t = re.sub(r"\s+", " ", str(t or "")).strip()
    return t[:40]


def topics(conn, n: int = 3, days: float | None = None,
           now: float | None = None) -> list[str]:
    """这两天大家在聊什么。旧的不给，免得她说的是上周的新闻。"""
    _need(conn)
    span = days if days is not None else TOPIC_DAYS
    since = _now(now) - span * 86400
    rows = conn.execute(
        "select title from topic where last_at>=? order by hot desc, last_at desc limit ?",
        (since, n)).fetchall()
    return [r[0] for r in rows]


def line_topics(conn, n: int = 3, now: float | None = None) -> str:
    ts = topics(conn, n=n, now=now)
    if not ts:
        return ""
    return "这两天网上在聊：" + "、".join(ts) + "。"


def sweep_topic(conn, now: float | None = None) -> int:
    """半个月前的话题直接删，别把库撑成新闻存档。"""
    _need(conn)
    cur = conn.execute("delete from topic where last_at<?",
                       (_now(now) - 15 * 86400,))
    conn.commit()
    return cur.rowcount


def stats(conn) -> dict:
    _need(conn)
    total = conn.execute("select count(*) from term").fetchone()[0]
    live = conn.execute("select count(*) from term where state=1").fetchone()[0]
    unk = conn.execute("select count(*) from unknown").fetchone()[0]
    return {"total": total, "live": live, "unknown": unk}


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
    case("表建起来了", stats(conn)["total"] == 0)

    case("引号里的词抓得到", "绝绝子" in candidates("这也太“绝绝子”了吧"))
    case("网络缩写抓得到", "yyds" in candidates("他是 yyds 啊"))
    case("普通词不乱抓", candidates("我今天去食堂吃饭了") == [])
    case("太短的不要", candidates("“啊”") == [])
    case("太长的不要", candidates("“" + "一" * 20 + "”") == [])

    case("生词先进本子", hear(conn, "这人太“赛博”了") == [])
    case("生词本记着了", any(x["term"] == "赛博" for x in unknown_list(conn)))

    # 不懂就问：一次一个、一天一次、问过不追、正经不问
    case("不懂能问", "赛博" in ask_line(conn, now=10_000))
    case("问过就记下", conn.execute(
        "select asked from unknown where term='赛博'").fetchone()[0] == 1)
    case("一天不追第二遍", ask_line(conn, now=10_100) == "")
    case("正经场合不问", ask_line(conn, now=10_000 + ASK_COOL * 2, occasion="正经") == "")
    hear(conn, "他又说“破防”了", when=20_000)
    case("隔天换个词问", "破防" in ask_line(conn, now=10_000 + ASK_COOL + 5_000))
    case("问过的词不再问", "赛博" not in ask_line(conn, now=10_000 + ASK_COOL * 3))

    d = add(conn, "绝绝子", "好到夸张，带点阴阳", tag="夸人", example="这饭绝绝子")
    case("教一个词能存", d.get("term") == "绝绝子")
    case("教会了就从生词本删掉", not any(x["term"] == "绝绝子" for x in unknown_list(conn)))
    case("教过的立刻能用", len(pool(conn)) == 1)
    case("解释带出来", "夸张" in pool(conn)[0]["meaning"])
    case("出口是一行", line(conn).startswith("最近常听到："))

    add(conn, "yyds", "永远的神，夸到顶了", tag="缩写")
    case("两个词都在池里", len(pool(conn)) == 2)
    case("给类型能优先", pool(conn, tag="缩写")[0]["term"] == "yyds")

    hear(conn, "他真“绝绝子”", when=time.time())
    case("听一次热度涨", _row(conn, "绝绝子")["heat"] > 0.5)
    case("听过次数记上了", _row(conn, "绝绝子")["uses"] >= 2)

    spoke(conn, "绝绝子")
    case("说过一次记上了", _row(conn, "绝绝子")["said"] == 1)
    case("用一次热度掉", _row(conn, "绝绝子")["heat"] < 1.0)

    t0 = time.time()
    add(conn, "凉词", "已经过气的", when=t0 - 100 * 86400)
    case("老词会被降温", decay(conn, now=t0)["cooled"] >= 1)
    case("凉透的退役", _row(conn, "凉词")["state"] == 2)
    case("退役的不进池", all(x["term"] != "凉词" for x in pool(conn)))

    case("重复教不重复开卡", add(conn, "yyds", "永远的神")["id"] == _row(conn, "yyds")["id"])
    case("类型不认识就归杂", add(conn, "破防", "绷不住了", tag="乱写")["tag"] == "杂")
    case("空词不收", add(conn, "", "") == {})
    case("太长不收", add(conn, "一二三四五六七八九十一二三", "x") == {})

    case("话题能存", put_topic(conn, "影院飘出脚臭全场暂停", "搞笑", "百度", 9000))
    case("同一话题不重复", put_topic(conn, "影院飘出脚臭全场暂停", "搞笑", "百度", 9000) is False)
    put_topic(conn, "冬至之后会更冷吗", "生活", "百度", 8000)
    case("话题取得出来", len(topics(conn, n=3)) == 2)
    case("话题是一行", line_topics(conn).startswith("这两天网上在聊："))
    case("太旧的话题不给", topics(conn, now=time.time() + 30 * 86400) == [])
    # 查词：全程离线，fetch 是假的
    PAGE = ('<div class="a" role="text">网络用语：即“永远的神”的缩写，常被粉丝用来赞赏自己的爱豆。</div>'
            '<div role="text">已解锁全部!点击进入观赏! 互动体验最好的 大秀直播 浏览器搜索：3kpkp点com</div>'
            '<div role="text">yyds，也被称作歪歪滴艾斯，网络流行语，即“永远的神”的缩写。</div>'
            '<div role="text">短</div>')
    case("抽得出解释", len(parse(PAGE)) == 2)
    case("广告被滤掉", not any("点击进入" in x for x in parse(PAGE)))
    case("太短的不要", not any(x == "短" for x in parse(PAGE)))
    case("抽不到就空", parse("<html>什么都没有</html>") == [])

    # 消化：标题洗成解释，挑不出解释就不学
    TITLE = "破防了，因为答案就是破防#谐音梗 #星宮雲 #搞笑"
    GOOD = "网络用语：破除防御的简称。原指在游戏中突破了对方的防御。现指心理防线被突破。"
    case("话题标签洗得掉", "#" not in tidy(TITLE) and "星宮雲" not in tidy(TITLE))
    case("前缀洗得掉", tidy(GOOD).startswith("破除防御"))
    case("挑得出解释", "破除防御" in tidy(pick([TITLE, GOOD])))
    case("全是标题就不挑", pick([TITLE]) == "")

    from . import emotion as _em
    conn2 = sqlite3.connect(":memory:"); conn2.row_factory = sqlite3.Row
    _em._migrate(conn2); ensure(conn2)
    got = lookup(conn2, "yyds", fetch=lambda u: PAGE, now=50_000)
    case("查词走得通", len(got) == 2)
    case("一天只查一次", lookup(conn2, "栓Q", fetch=lambda u: PAGE, now=50_100) == [])
    d0 = learn_by_lookup(conn2, "栓Q", fetch=lambda u: PAGE, now=50_100 + SEARCH_COOL)
    case("查到的能存成词卡", d0.get("source") == "搜" and d0.get("state") == 1)
    # 出口：听来的和查来的口吻要分开
    learn_line = line(conn2)
    case("查来的单独说", "你自己查过" in learn_line and "栓Q" in learn_line)
    case("出口不重复词", "栓Q（栓Q" not in learn_line)

    case("查过的词不再查", lookup(conn2, "栓Q", fetch=lambda u: PAGE,
                            now=50_100 + SEARCH_COOL * 9) == [])
    case("网不通不报错", lookup(conn2, "新词", fetch=lambda u: 1 / 0,
                          now=50_100 + SEARCH_COOL * 20) == [])

    # 自己查到也算学会（放最后，免得把词池数量算乱）
    q = from_search(conn, "破防", "防御被击穿，绷不住了", tag="抽象")
    case("搜到的存成词卡", q.get("state") == 1 and q.get("source") == "搜")
    case("搜过就不再问", not any(x["term"] == "破防" for x in unknown_list(conn)))

    case("旧话题会被清掉", sweep_topic(conn, now=time.time() + 30 * 86400) >= 1)

    print(f"\n{ok}/{ok + fail} 通过")
    return 0 if ok and not fail else 1


def _demo():
    conn = _mem()
    add(conn, "抽象", "离谱到好笑，不讲道理", tag="抽象", example="你这操作太抽象了")
    add(conn, "阴阳", "说反话挤兑人，不正面骂", tag="阴阳", example="哟，您可真是大忙人")
    add(conn, "绷不住了", "忍不住了，笑或哭都行", tag="抽象")
    hear(conn, "这“抽象”得有点过分")
    hear(conn, "他这人真“赛博”")
    print("词池：", [x["term"] for x in pool(conn)])
    print("出口：", line(conn))
    print("生词本：", [x["term"] for x in unknown_list(conn)])
    print("统计：", stats(conn))


def _cli():
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    if cmd == "check":
        raise SystemExit(_check())
    if cmd == "demo":
        _demo()
        return
    if cmd == "look":
        import sys as _s
        word = _s.argv[2] if len(_s.argv) > 2 else ""
        if not word:
            raise SystemExit("用法：python3 -m core.learn look 破防")
        c = _open()
        got = lookup(c, word)
        if not got:
            print("没查到，或者说今天已经查过一次了。")
        for x in got:
            print("·", x)
        return
    if cmd == "unknown":
        import tempfile, os
        conn = _open()
        print(json.dumps(unknown_list(conn), ensure_ascii=False, indent=2))
        return
    if cmd == "decay":
        conn = _open()
        print(json.dumps(decay(conn), ensure_ascii=False))
        return
    if cmd == "add":
        conn = _open()
        term = sys.argv[2]
        meaning = sys.argv[3] if len(sys.argv) > 3 else ""
        tag = sys.argv[4] if len(sys.argv) > 4 else "杂"
        print(json.dumps(add(conn, term, meaning, tag=tag, source="手动"),
                         ensure_ascii=False))
        return
    conn = _open()
    rows = conn.execute("select term,tag,meaning,heat,state,uses,said from term"
                        " order by heat desc").fetchall()
    print(f"{'词':<12}{'类型':<6}{'热度':<6}{'状态':<5}{'听/说':<8}意思")
    for r in rows:
        st = {0: "待确认", 1: "在用", 2: "退役"}.get(r[4], r[4])
        print(f"{r[0]:<12}{r[1]:<6}{r[3]:<6.2f}{st:<5}{r[5]}/{r[6]:<5}{r[2]}")


def _open():
    from . import emotion
    from .bridge import DEFAULT_DB
    return emotion.connect(DEFAULT_DB)


if __name__ == "__main__":
    _cli()
