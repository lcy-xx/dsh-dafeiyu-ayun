"""主动性：她什么时候开口、为什么开口。

这一层只产出两样东西——「该不该开口」和「因为什么开口」。一句现成的话都不存，
开口说的每个字都由模型当场生成。一旦这里开始攒台词，鱼就立刻变成客服。

核心是三个东西：
    由头（cue）   一件具体的事：他没回结果、她刚才话说重了、他惯常那个钟点
    保质期（ttl） 由头过期就作废，不攒着。过两天突然提起旧事是最像人机的行为
    抑制（gate）  每天几次、隔多久、连说两句没回就收手、深夜免打扰

用法：

    from core.proactive import Proactive
    p = Proactive(conn, persona="yu")

    p.note_user("私聊:主人")                 # 他说话了，重置未回计数
    p.spawn("私聊:主人", "补一句", "刚才语气冲了")   # 记一条由头
    r = p.idle("私聊:主人", relation="owner", state=state)
    if r["should"]:
        r["prompt"]     # 拼进系统提示，让模型自己说
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

from . import selfstate as inner_mod

ROOT = Path(__file__).resolve().parent.parent
with open(ROOT / "config" / "emotion.json", "r", encoding="utf-8") as _f:
    CFG = json.load(_f)

P = CFG.get("proactive", {})
I = CFG.get("inner", {})

KINDS = ("补一句", "余温", "追问结果", "沉默", "唤起", "挂念")

# 由头文案模板——注意这是「为什么开口」，不是「要说什么」
CUE_TEXT = {
    "补一句": "刚才那几句你话说得有点重，一直没顺过来。",
    "余温": "他先前那句听着不太对劲，你还惦记着。",
    "追问结果": "他之前提过这件事，到现在还没说结果。",
    "沉默": "有一阵没说话了。",
    "唤起": "群里正聊到的事，跟你记得的那件事撞上了。",
    "挂念": "你自己心里挂着这件事。",
}

# 未结之事的锚词：出现这些，就孵一条「追问结果」
PENDING = ("答辩", "面试", "考试", "体检", "复查", "出差", "加班", "赶稿", "交稿",
           "报到", "开学", "放假", "搬家", "搬家", "入职", "离职", "报名", "面试",
           "比赛", "汇报", "开会", "见家长", "复查", "手术", "住院")
TIME_HINT = ("明天", "后天", "下周", "下个月", "周", "号", "点", "下午", "上午", "晚上",
             "今晚", "早上", "月底", "期末", "月底")

STOP = {"什么", "怎么", "就是", "这个", "那个", "我们", "你们", "他们", "因为", "所以",
        "但是", "然后", "现在", "可以", "不是", "没有", "知道", "时候", "一下", "真的",
        "其实", "已经", "还是", "或者", "如果", "自己", "感觉", "觉得", "东西", "事情",
        "问题", "今天", "明天", "昨天", "这样", "那样", "有点", "一点", "不是", "可能",
        "应该", "需要", "看到", "听到", "说话", "哈哈", "好的", "行吧", "没事", "怎么"}


def _now() -> float:
    return time.time()


# ------------------------------------------------------------------ 建表
def ensure(conn) -> None:
    conn.executescript("""
    create table if not exists proactive_cue(
        id integer primary key autoincrement,
        persona text not null,
        scope text not null,
        kind text not null,
        text text not null,
        subject text,
        born real not null,
        expire real not null,
        weight real default 0.50,
        closed integer default 0,
        used integer default 0
    );
    create index if not exists idx_cue_scope on proactive_cue(persona, scope, closed);
    create table if not exists proactive_log(
        id integer primary key autoincrement,
        persona text not null,
        scope text not null,
        at real not null,
        kind text not null,
        move text,
        played integer default 0,
        cue_id integer
    );
    create table if not exists proactive_state(
        persona text not null,
        scope text not null,
        last_user_at real default 0,
        last_pro_at real default 0,
        day text default '',
        day_count integer default 0,
        miss_streak integer default 0,
        primary key(persona, scope)
    );
    create table if not exists joke_lex(
        persona text not null,
        scope text not null,
        word text not null,
        hits integer default 1,
        last_used real default 0,
        primary key(persona, scope, word)
    );
    """)
    conn.commit()


# ------------------------------------------------------------------ 由头
def spawn(conn, persona: str, scope: str, kind: str, text: str,
          subject: str | None = None, ttl_min: float | None = None,
          weight: float = 0.5, born: float | None = None) -> int | None:
    """记一条由头。同类同 subject 已存在就更新，不重复叠。"""
    if kind not in KINDS:
        raise ValueError(f"未知由头类型 {kind}")
    ensure(conn)
    t = born if born is not None else _now()
    ttl = ttl_min if ttl_min is not None else P.get("ttl_min", {}).get(kind, 120)
    expire = t + ttl * 60.0
    if subject:
        old = conn.execute(
            "select id from proactive_cue where persona=? and scope=? and kind=? "
            "and subject=? and closed=0", (persona, scope, kind, subject)).fetchone()
        if old:
            conn.execute("update proactive_cue set text=?, expire=?, weight=? where id=?",
                         (text, expire, weight, old[0]))
            conn.commit()
            return old[0]
    cur = conn.execute(
        "insert into proactive_cue(persona, scope, kind, text, subject, born, expire, weight) "
        "values (?,?,?,?,?,?,?,?)",
        (persona, scope, kind, text, subject, t, expire, weight))
    conn.commit()
    return cur.lastrowid


def close(conn, persona: str, scope: str, subject: str | None = None,
          cue_id: int | None = None) -> int:
    """闭环：事情有结果了、已经提过了，当场作废，不许再提。"""
    ensure(conn)
    if cue_id is not None:
        cur = conn.execute("update proactive_cue set closed=1 where id=?", (cue_id,))
    elif subject:
        cur = conn.execute(
            "update proactive_cue set closed=1 where persona=? and scope=? and subject=? and closed=0",
            (persona, scope, subject))
    else:
        return 0
    conn.commit()
    return cur.rowcount


def sweep(conn, now: float | None = None) -> int:
    """过期由头标死。攒着不扔，隔天突然提起就成了翻旧账。"""
    ensure(conn)
    t = now or _now()
    cur = conn.execute(
        "update proactive_cue set closed=2 where closed=0 and expire<=?", (t,))
    conn.commit()
    return cur.rowcount


def pick(conn, persona: str, scope: str, now: float | None = None) -> dict | None:
    """挑一条还没过期、最该说的。按 weight 与剩余时间综合排。"""
    ensure(conn)
    t = now or _now()
    sweep(conn, t)
    rows = conn.execute(
        "select id, kind, text, subject, born, expire, weight from proactive_cue "
        "where persona=? and scope=? and closed=0 and used=0 order by weight desc, expire asc",
        (persona, scope)).fetchall()
    if not rows:
        return None
    # 越接近过期越急，权重加成
    best, best_score = None, -1.0
    for cid, kind, text, subject, born, exp, w in rows:
        left = max(0.0, exp - t) / max(1.0, exp - born)   # 1 = 刚生，0 = 将死
        urgent = 0.35 * (1.0 - left)
        score = float(w) + urgent
        if score > best_score:
            best_score, best = score, {
                "id": cid, "kind": kind, "cue": text, "subject": subject,
                "expire": exp, "weight": w, "score": round(score, 3)}
    return best


# ------------------------------------------------------------------ 状态
def _state(conn, persona: str, scope: str):
    ensure(conn)
    row = conn.execute(
        "select last_user_at, last_pro_at, day, day_count, miss_streak from proactive_state "
        "where persona=? and scope=?", (persona, scope)).fetchone()
    if not row:
        conn.execute("insert into proactive_state(persona, scope) values (?,?)",
                     (persona, scope))
        conn.commit()
        return [0.0, 0.0, "", 0, 0]
    return list(row)


def note_user(conn, persona: str, scope: str, now: float | None = None) -> None:
    """他说话了：清零未回计数，记下最后活动时间。"""
    t = now or _now()
    _state(conn, persona, scope)
    conn.execute("update proactive_state set last_user_at=?, miss_streak=0 "
                 "where persona=? and scope=?", (t, persona, scope))
    conn.commit()


def _bump_pro(conn, persona: str, scope: str, day: str, now: float) -> None:
    st = _state(conn, persona, scope)
    if st[2] != day:
        conn.execute("update proactive_state set day=?, day_count=1, last_pro_at=?, miss_streak=? "
                     "where persona=? and scope=?", (day, now, st[4] + 1, persona, scope))
    else:
        conn.execute("update proactive_state set day_count=day_count+1, last_pro_at=?, "
                     "miss_streak=miss_streak+1 where persona=? and scope=?",
                     (now, persona, scope))
    conn.commit()


# ------------------------------------------------------------------ 抑制
def gate(conn, persona: str, scope: str, relation: str = "owner",
         group: bool = False, now: float | None = None,
         inner: "inner_mod.Inner | None" = None, state: dict | None = None,
         has_cue: bool = False) -> tuple[bool, str]:
    """该不该开口。

    先看她想不想（urge），再看几条底线：生人、群里、半夜、刷屏、连发没回。
    配额不再按天算——她想说的时候一天多几句是自然的，她没那个劲儿就不说。
    """
    t = now or _now()
    st = _state(conn, persona, scope)
    last_user, last_pro, day, cnt, miss = st

    if relation == "stranger" or P.get("daily_cap", {}).get(relation, 0) <= 0:
        return False, "生人不主动"
    if group and not P.get("group_allow", False):
        return False, "群里不主动找话"

    # 防刷屏：一小时内最多两条，这是兜底，不是主逻辑
    flood = P.get("flood_per_hour", 2)
    row = conn.execute("select count(*) from proactive_log where persona=? and scope=? and at>?",
                       (persona, scope, t - 3600)).fetchone()
    if row and row[0] >= flood:
        return False, "刚说过，歇会儿"

    if last_pro and (t - last_pro) < P.get("cooldown_min", 20) * 60:
        return False, "冷却没到"
    if miss >= P.get("no_reply_stop", 2):
        return False, "连着没回，收手"
    hour = int(time.strftime("%H", time.localtime(t)))
    q0, q1 = P.get("quiet_hours", [1, 7])
    if q0 <= hour < q1 and last_user < (t - 3600):
        return False, "这个点不打扰"

    # 她自己的状态：想不想说、有没有力气
    if inner is not None:
        snap = inner.tick(scope, state, t)
        # 有件事压着的时候门槛低一些：累也会说一句，这叫放不下
        th = I.get("urge_threshold_with_cue", 0.34) if has_cue else I.get("urge_threshold", 0.45)
        tired = I.get("tired_energy", 0.32)
        override = I.get("tired_override", 0.72)
        if snap["urge"] < th:
            return False, f"这会儿没那个劲儿（想说话 {snap['urge']:.2f}）"
        # 累了不是消失：照样开口，只是话说得短。真到撑不住才不出声
        if snap["energy"] < I.get("tired_floor", 0.12) and snap["urge"] < override:
            return False, "太累了，不想说话"
    return True, "ok"


def silence_cue(conn, persona: str, scope: str, relation: str = "owner",
                now: float | None = None) -> dict | None:
    """没有具体由头时，只有长时间沉默能当弱由头，而且要有惯常钟点作依托。"""
    t = now or _now()
    st = _state(conn, persona, scope)
    last_user = st[0]
    if not last_user:
        return None
    hours = (t - last_user) / 3600.0
    need = P.get("silence_hours", {}).get(relation, 999)
    if hours < need:
        return None
    hour = int(time.strftime("%H", time.localtime(t)))
    if hour not in P.get("habit_hours", [10, 14, 21, 22, 23]):
        return None
    return {"id": None, "kind": "沉默", "cue": CUE_TEXT["沉默"],
            "subject": None, "weight": 0.30, "score": 0.3}


# ------------------------------------------------------------------ 手法
def density(conn, persona: str, scope: str, window: int | None = None) -> dict:
    """最近若干条主动里，带手法的占几条。用来让节奏有起伏，不每句都玩。"""
    w = window or P.get("density", {}).get("window", 10)
    rows = conn.execute(
        "select played, move from proactive_log where persona=? and scope=? "
        "order by id desc limit ?", (persona, scope, w)).fetchall()
    played = sum(1 for r in rows if r[0])
    streak = 0
    for r in rows:
        if r[0]:
            streak += 1
        else:
            break
    return {"n": len(rows), "played": played, "streak": streak,
            "recent_moves": [r[1] for r in rows if r[1]]}


def learn_lexicon(conn, persona: str, scope: str, texts: list[str]) -> int:
    """从他说过的话里捡玩意：引号里的词、反复出现的怪词。这是他俩的内部梗。"""
    ensure(conn)
    got: dict[str, int] = {}
    joined = []
    for t in texts:
        for m in re.findall(r"[「『“\"]([^」』”\"]{2,8})[」』”\"]", t):
            w = m.strip()
            if w and not re.fullmatch(r"[\d\W]+", w):
                got[w] = got.get(w, 0) + 3          # 引号强调，权重高
        joined.append(re.sub(r"[^\u4e00-\u9fa5A-Za-z]", " ", t))
    cnt: dict[str, int] = {}
    for line in joined:
        for seg in line.split():
            for n in (2, 3, 4):
                for i in range(len(seg) - n + 1):
                    w = seg[i:i + n]
                    if w in STOP or any(ch in STOP for ch in (w,)):
                        continue
                    cnt[w] = cnt.get(w, 0) + 1
    for w, c in cnt.items():
        if c >= 3:                                # 至少三次，才够格当内部梗
            got[w] = max(got.get(w, 0), c)
    n = 0
    for w, score in got.items():
        conn.execute(
            "insert into joke_lex(persona, scope, word, hits) values (?,?,?,?) "
            "on conflict(persona, scope, word) do update set hits=hits+1",
            (persona, scope, w, score))
        n += 1
    conn.commit()
    return n


def _moves_cfg(conn) -> dict:
    return CFG.get("style", {}).get("moves", {})


def choose_move(conn, persona: str, scope: str, level: float,
                state: dict | None = None) -> dict:
    """挑一个手法建议。可以给，也可以不给——不给就是平平说，人本来就有静的时候。"""
    d = density(conn, persona, scope)
    dens = P.get("density", {})
    neg = P.get("neg_guard", 0.5)
    if state:
        bad = max(state.get("anger", 0), state.get("sadness", 0), state.get("fear", 0))
        if bad >= neg:
            return {"play": False, "move": None, "why": "情绪重，不给梗"}
    if level < 0.42:
        return {"play": False, "move": None, "why": "这会儿松不开"}
    if d["streak"] >= dens.get("rest_after", 2):
        return {"play": False, "move": None, "why": "连着玩了两句，这句落一下"}
    if d["n"] >= dens.get("window", 10) and d["played"] >= dens.get("max_played", 6):
        return {"play": False, "move": None, "why": "最近玩得太密"}
    # 有内部梗，优先回旋镖
    row = conn.execute(
        "select word from joke_lex where persona=? and scope=? order by hits desc, last_used asc limit 1",
        (persona, scope)).fetchone()
    if row and (d["n"] < 4 or d["played"] < dens.get("max_played", 6)):
        conn.execute("update joke_lex set last_used=? where persona=? and scope=? and word=?",
                     (_now(), persona, scope, row[0]))
        conn.commit()
        return {"play": True, "move": "回旋镖", "why": "有内部梗",
                "hint": f"把他说过的「{row[0]}」再提一次，像老梗回收，别解释"}
    pool = [m for m in _moves_cfg(conn) if m not in d["recent_moves"][:3]]
    if not pool:
        pool = list(_moves_cfg(conn))
    mv = pool[0]
    return {"play": True, "move": mv, "why": "换个手法",
            "hint": _moves_cfg(conn)[mv]}


# ------------------------------------------------------------------ 开口
def render(cue: dict, move: dict, relation: str = "owner", group: bool = False) -> str:
    """只给由头、心情和分寸，不给句子。"""
    base = P.get("base", 0.48)
    cap = P.get("cap", 0.80)
    if group:
        lines = [
            "你来接一句。",
            f"由头：{cue['cue']}",
            "只说一句，别追问，别把私聊里的情绪带进来。他接不接都行。",
            "不要问「在吗」「在忙吗」「吃了吗」，直接说事。",
        ]
        return "".join(lines)
    lines = [
        "你想先开口跟他说一句。",
        f"由头：{cue['cue']}",
        f"说法松紧按 {base:.2f} 来，别超过 {cap:.2f}；别客套，别铺垫，直接说你想到的那点。",
    ]
    if cue.get("tired"):
        lines.append("你现在有点累，就说一两句，别铺开，说完就停。")
    if move.get("play"):
        lines.append(f"这一句可以玩一下：{move['hint']}。")
    else:
        lines.append("这一句平平说就行，不用逗。")
    lines.append("一两句，说完停，不追问。不要问「在吗」「在忙吗」「吃了吗」，也不要复述他原话。")
    if relation == "acquainted":
        lines.append("半熟关系，玩笑收着点。")
    return "".join(lines)


class Proactive:
    """给 bridge 用的薄封装。"""

    def __init__(self, conn, persona: str = "yu", inner: "inner_mod.Inner | None" = None):
        self.conn = conn
        self.persona = persona
        ensure(conn)
        self.inner = inner or inner_mod.Inner(conn, persona)

    # 他说话了
    def note_user(self, scope: str, now: float | None = None) -> None:
        note_user(self.conn, self.persona, scope, now)

    # 记一条由头
    def spawn(self, scope: str, kind: str, text: str | None = None,
              subject: str | None = None, ttl_min: float | None = None,
              weight: float = 0.5) -> int | None:
        return spawn(self.conn, self.persona, scope, kind,
                     text or CUE_TEXT.get(kind, kind), subject, ttl_min, weight)

    def close(self, scope: str, subject: str | None = None, cue_id: int | None = None) -> int:
        return close(self.conn, self.persona, scope, subject, cue_id)

    def feed_text(self, scope: str, text: str) -> None:
        """从一句里自动孵由头：未结的事、说重了的话。"""
        t = _now()
        if any(k in text for k in PENDING) and any(k in text for k in TIME_HINT):
            subj = next((k for k in PENDING if k in text), "事")
            spawn(self.conn, self.persona, scope, "追问结果",
                  f"他提过{_phrase(text, subj)}，还没说结果。",
                  subject=subj, weight=0.7, born=t)
        if any(k in text for k in ("你什么意思", "你闭嘴", "滚", "别说了", "烦不烦")):
            spawn(self.conn, self.persona, scope, "补一句",
                  CUE_TEXT["补一句"], subject="tension", weight=0.8, born=t)
        if re.search(r"(算了|随便你|当我没说|没事了)", text) and any(
                k in text for k in ("不", "烦", "气", "难受", "委屈", "哭")):
            spawn(self.conn, self.persona, scope, "余温",
                  CUE_TEXT["余温"], subject="weiyu", weight=0.6, born=t)

    # 由头撞上群里的话题
    def recall(self, scope: str, topic: str, relation: str = "owner",
               now: float | None = None) -> dict | None:
        """群里唯一的口子：话题撞上她记得的事。这是接话，不是主动找话。"""
        if not P.get("recall_allow", True):
            return None
        t = now or _now()
        # 不套群聊禁令（那管的是主动找话），其余抑制照旧
        ok, _ = gate(self.conn, self.persona, scope, relation, group=False, now=t,
                     inner=self.inner, has_cue=True)
        if not ok:
            return None
        rows = self.conn.execute(
            "select id, kind, text, subject, weight from proactive_cue "
            "where persona=? and scope=? and closed=0 and used=0", (self.persona, scope)).fetchall()
        for cid, kind, text, subject, w in rows:
            if subject and (subject in topic or any(c in topic for c in subject)):
                return {"cue_id": cid, "kind": kind, "cue": text, "subject": subject}
        for w, in self.conn.execute(
                "select word from joke_lex where persona=? and scope=? and hits>=3",
                (self.persona, scope)).fetchall():
            if w and w in topic:
                return {"cue_id": None, "kind": "唤起", "cue": f"话题里出现了「{w}」，跟你们之间的事有关",
                        "subject": w}
        return None

    # 该不该开口
    def idle(self, scope: str, relation: str = "owner", state: dict | None = None,
             group: bool = False, now: float | None = None) -> dict:
        t = now or _now()
        cue = pick(self.conn, self.persona, scope, t)
        ok, why = gate(self.conn, self.persona, scope, relation, group=group, now=t,
                       inner=self.inner, state=state, has_cue=cue is not None)
        if not ok:
            return {"should": False, "why": why,
                    "inner": self.inner.tick(scope, state, t)}
        if cue is None:
            cue = silence_cue(self.conn, self.persona, scope, relation, t)
        if cue is None:
            return {"should": False, "why": "没有由头",
                    "inner": self.inner.tick(scope, state, t)}
        from . import style
        level = P.get("base", 0.48)
        if state:
            level = style.resolve(state, "闲聊", relation)["level"]
            # 主动开口本身就是松弛行为：不让她比默认更收，也不许顶到整活
            level = min(P.get("cap", 0.80), max(level, P.get("base", 0.48)))
        snap = self.inner.tick(scope, state, t)
        cue = dict(cue, tired=snap["energy"] < I.get("tired_energy", 0.32))
        if snap["energy"] < I.get("tired_energy", 0.32):
            move = {"play": False, "move": None, "why": "累了，不玩"}
        else:
            move = choose_move(self.conn, self.persona, scope, level, state)
        prompt = render(cue, move, relation, group)
        return {
            "should": True,
            "cue": cue["cue"],
            "kind": cue["kind"],
            "cue_id": cue["id"],
            "abstract": round(level, 2),
            "move": move.get("move"),
            "played": bool(move.get("play")),
            "why": move.get("why"),
            "prompt": prompt,
            "inner": snap,
        }

    # 记一次开口
    def log(self, scope: str, kind: str, move: str | None, cue_id: int | None,
            played: bool = False, now: float | None = None) -> None:
        t = now or _now()
        today = time.strftime("%Y-%m-%d", time.localtime(t))
        self.conn.execute(
            "insert into proactive_log(persona, scope, at, kind, move, played, cue_id) "
            "values (?,?,?,?,?,?,?)",
            (self.persona, scope, t, kind, move, 1 if played else 0, cue_id))
        if cue_id:
            self.conn.execute("update proactive_cue set used=1 where id=?", (cue_id,))
        self.inner.spoke(scope, t)
        _bump_pro(self.conn, self.persona, scope, today, t)
        self.conn.commit()


def _phrase(text: str, key: str) -> str:
    """从原话里截一小段，保留他的说法。"""
    i = text.find(key)
    s = max(0, i - 4)
    seg = text[s:i + len(key) + 6].strip()
    return f"「{seg}」" if seg else key


# ------------------------------------------------------------------ 自测
def _mem():
    import sqlite3
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    ensure(conn)
    return conn


def cmd_demo() -> None:
    import time as _t
    conn = _mem()
    p = Proactive(conn, "yu")
    lt = _t.localtime()
    t0 = _t.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 10, 0, 0, 0, 0, -1))   # 本地十点
    st = {"anger": .10, "sadness": .20, "joy": .55, "closeness": .70, "satisfaction": .55}

    def quiet(scope, from_hours_ago, energy=0.65, miss=0.2, now=None):
        inner_mod.ensure(conn)
        conn.execute(
            "insert or replace into inner_state(persona, scope, energy, miss, at, turns) "
            "values (?,?,?,?,?,0)",
            (p.persona, scope, energy, miss, (now or t0) - from_hours_ago * 3600))
        conn.commit()

    print("== 场景一：中午，他二十小时前说「明天下午答辩」，之后一直没来 ==")
    p.note_user("私聊:主人", t0 - 3600 * 20)
    p.feed_text("私聊:主人", "明天下午答辩，有点慌")
    conn.execute("update proactive_cue set born=?, expire=?", (t0 - 3600 * 20, t0 + 3600 * 4))
    conn.commit()
    quiet("私聊:主人", 20)
    r = p.idle("私聊:主人", "owner", st, now=t0)
    print("她想说话", r.get("inner", {}).get("urge"), "|", r.get("inner", {}).get("label"))
    print("should:", r.get("should"), "| 由头:", r.get("kind"), "| 手法:", r.get("move"))
    print(r.get("prompt", ""))
    print()

    print("== 场景二：隔了三天才想起同一件事 ==")
    quiet("私聊:主人", 72, now=t0 + 86400 * 3)
    r2 = p.idle("私聊:主人", "owner", st, now=t0 + 86400 * 3)
    print("should:", r2.get("should"), "| 由头:", r2.get("kind"),
          "→ 追问结果早过期了，只剩「有一阵没说话了」")
    print()

    print("== 场景三：他回了她一句，想念就掉下去 ==")
    p.note_user("私聊:主人", t0 + 86400 * 3 + 60)
    p.inner.touched("私聊:主人", t0 + 86400 * 3 + 60)
    r3 = p.idle("私聊:主人", "owner", st, now=t0 + 86400 * 3 + 120)
    print("她想说话", r3.get("inner", {}).get("urge"), "| should:", r3.get("should"), "|", r3.get("why"))
    print()

    print("== 场景四：凌晨三点，心里堵着事，人也没劲 ==")
    night = t0 + 17 * 3600
    p.spawn("私聊:主人", "余温", subject="weiyu", weight=.8)
    conn.execute("update proactive_cue set born=?, expire=? where subject='weiyu'",
                 (night - 1800, night + 3600))
    conn.commit()
    quiet("私聊:主人", 2, energy=0.35, now=night)
    r4 = p.idle("私聊:主人", "owner", st, now=night)
    print("她想说话", r4.get("inner", {}).get("urge"), "|", r4.get("inner", {}).get("label"))
    print("should:", r4.get("should"), "| 由头:", r4.get("kind"))
    if r4.get("should"):
        print(r4.get("prompt"))
    print()

    print("== 场景五：群里有人聊到答辩 ==")
    p.note_user("群:发小", t0 - 600)
    p.feed_text("群:发小", "明天下午答辩，有点慌")
    conn.execute("update proactive_cue set born=?, expire=? where scope='群:发小'",
                 (t0 - 600, t0 + 3600 * 4))
    conn.commit()
    quiet("群:发小", 0.2)
    print("话题唤起:", p.recall("群:发小", "你们谁答辩过了", now=t0))
    g = p.idle("群:发小", "owner", None, group=True, now=t0)
    print("群里主动:", g.get("should"), "|", g.get("why"))


def cmd_check() -> int:
    import time as _t
    ok = 0
    fail = []
    base = _t.time()
    lt = _t.localtime(base)
    t0 = _t.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 10, 0, 0, 0, 0, -1))

    def case(name, cond):
        nonlocal ok
        if cond:
            ok += 1
        else:
            fail.append(name)

    def warm(pr, scope, now, miss=0.95, energy=0.75):
        inner_mod.ensure(pr.conn)
        pr.conn.execute(
            "insert or replace into inner_state(persona, scope, energy, miss, at, turns) "
            "values (?,?,?,?,?,0)", (pr.persona, scope, energy, miss, now))
        pr.conn.commit()

    # 1 补一句过期
    conn = _mem(); p = Proactive(conn, "yu")
    p.note_user("s", t0 - 3600)
    cid = p.spawn("s", "补一句", subject="tension", weight=.9)
    conn.execute("update proactive_cue set born=?, expire=?", (t0 - 7200, t0 - 3600))
    conn.commit()
    case("补一句过期不再出", p.idle("s", "owner", None, now=t0).get("should") is False)

    # 2 追问结果 24h 内还活着
    conn = _mem(); p = Proactive(conn, "yu")
    p.note_user("s", t0 - 600)
    p.feed_text("s", "明天下午答辩")
    warm(p, "s", t0)
    case("追问结果能出", p.idle("s", "owner", {"anger": .1, "joy": .6, "closeness": .7,
                                            "sadness": .1, "satisfaction": .5}, now=t0).get("should") is True)

    # 3 群里默认不主动
    conn = _mem(); p = Proactive(conn, "yu")
    p.note_user("g", t0 - 600); p.feed_text("g", "明天下午答辩")
    case("群里不主动", p.idle("g", "owner", None, group=True, now=t0)["why"] == "群里不主动找话")

    # 4 生人
    conn = _mem(); p = Proactive(conn, "yu")
    p.note_user("s", t0 - 600); p.feed_text("s", "明天下午答辩")
    case("生人不主动", p.idle("s", "stranger", None, now=t0).get("should") is False)

    # 5 防刷屏：一小时内说过两条就收
    conn = _mem(); p = Proactive(conn, "yu")
    p.note_user("s", t0 - 600)
    for i in range(2):
        p.log("s", "追问结果", None, None, True, now=t0 - 1200 + i * 300)
    conn.execute("update proactive_state set last_pro_at=?", (t0 - 1800,))
    conn.commit()
    p.spawn("s", "追问结果", subject="答辩", weight=.9)
    warm(p, "s", t0)
    case("一小时两条就收", p.idle("s", "owner", None, now=t0).get("should") is False)

    # 5a 没那个劲儿就不开口
    conn = _mem(); p = Proactive(conn, "yu")
    p.note_user("s", t0 - 600)
    p.spawn("s", "追问结果", subject="答辩", weight=.9)
    warm(p, "s", t0, miss=0.1, energy=0.5)
    case("没那个劲儿就不说", p.idle("s", "owner", None, now=t0).get("should") is False)

    # 5b 累了照样能说一句，只是短；真撑不住才不出声
    conn = _mem(); p = Proactive(conn, "yu")
    p.note_user("s", t0 - 600)
    p.spawn("s", "追问结果", subject="答辩", weight=.9)
    warm(p, "s", t0, miss=0.55, energy=0.15)
    r_tired = p.idle("s", "owner", None, now=t0)
    case("累了也能说一句", r_tired.get("should") is True)
    case("累的时候让话说短", "有点累" in r_tired.get("prompt", ""))

    conn = _mem(); p = Proactive(conn, "yu")
    p.note_user("s", t0 - 600)
    p.spawn("s", "追问结果", subject="答辩", weight=.6)
    warm(p, "s", t0, miss=0.40, energy=0.05)
    case("撑不住才不出声", p.idle("s", "owner", None, now=t0).get("should") is False)

    # 5b 他正聊着就放开
    conn = _mem(); p = Proactive(conn, "yu")
    p.note_user("s", t0 - 600)
    for i in range(4):          # 四个小时里来来回回，她开口 → 他回 → 她再开口
        p.log("s", "追问结果", None, None, True, now=t0 - 14400 + i * 3600)
        p.note_user("s", t0 - 14400 + i * 3600 + 60)
    p.spawn("s", "追问结果", subject="答辩", weight=.9)
    warm(p, "s", t0, miss=0.8, energy=0.8)
    case("他刚回过就想说就能说", p.idle("s", "owner", None, now=t0).get("should") is True)

    # 6 冷却
    conn = _mem(); p = Proactive(conn, "yu")
    p.note_user("s", t0 - 600); p.spawn("s", "追问结果", subject="答辩", weight=.9)
    conn.execute("update proactive_state set last_pro_at=?", (t0 - 60,))
    conn.commit()
    warm(p, "s", t0)
    case("刚说过歇一会儿", p.idle("s", "owner", None, now=t0)["why"] == "冷却没到")

    # 7 连发没回收手
    conn = _mem(); p = Proactive(conn, "yu")
    p.spawn("s", "追问结果", subject="答辩", weight=.9)
    p.log("s", "追问结果", None, None, False, now=t0 - 3000)
    p.log("s", "追问结果", None, None, False, now=t0 - 2000)
    case("连发没回收手", p.idle("s", "owner", None, now=t0).get("should") is False)

    # 8 深夜不打扰
    conn = _mem(); p = Proactive(conn, "yu")
    night = t0 - 9 * 3600      # 本地一点
    p.note_user("s", night - 7200); p.spawn("s", "追问结果", subject="答辩", weight=.9)
    case("深夜不打扰", p.idle("s", "owner", None, now=night)["why"] == "这个点不打扰")

    # 9 情绪重不给梗
    conn = _mem(); p = Proactive(conn, "yu")
    case("情绪重不给梗",
         choose_move(conn, "yu", "s", .8, {"anger": .7, "sadness": .6})["play"] is False)

    # 10 连着玩两句回落
    conn = _mem(); p = Proactive(conn, "yu")
    for i in range(2):
        p.log("s", "追问结果", "谐音", None, True, now=t0 - 1000 + i)
    case("连玩两句回落", choose_move(conn, "yu", "s", .8, {"anger": .1, "sadness": .1})["play"] is False)

    # 11 内部梗优先
    conn = _mem(); p = Proactive(conn, "yu")
    learn_lexicon(conn, "yu", "s", ["我跟你说那个「大肥鱼」真的绝了", "大肥鱼大肥鱼"])
    mv = choose_move(conn, "yu", "s", .7, {"anger": .1, "sadness": .1})
    case("内部梗优先回旋镖", mv.get("move") == "回旋镖")

    # 12 沉默要有惯常钟点
    conn = _mem(); p = Proactive(conn, "yu")
    p.note_user("s", t0 - 3600 * 20)
    warm(p, "s", t0)
    case("沉默弱由头", p.idle("s", "owner", None, now=t0).get("kind") == "沉默")

    # 13 他说话清未回
    conn = _mem(); p = Proactive(conn, "yu")
    p.log("s", "追问结果", None, None, False, now=t0 - 3000)
    p.log("s", "追问结果", None, None, False, now=t0 - 2000)
    p.note_user("s", t0 - 60)
    case("他说话后清零", _state(conn, "yu", "s")[4] == 0)

    # 14 闭环后不再提
    conn = _mem(); p = Proactive(conn, "yu")
    p.note_user("s", t0 - 600)
    p.feed_text("s", "明天下午答辩")
    p.close("s", subject="答辩")
    case("闭环后不再提", pick(conn, "yu", "s", t0) is None)

    # 15 手法不重复
    conn = _mem(); p = Proactive(conn, "yu")
    p.log("s", "追问结果", "谐音", None, True, now=t0 - 900)
    mv = choose_move(conn, "yu", "s", .7, {"anger": .1})
    case("手法不重复", mv.get("move") != "谐音" or not mv.get("play"))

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
