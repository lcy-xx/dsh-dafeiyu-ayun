"""大肥鱼情绪系统 · 核心

八个通道，本地 SQLite，读取时按半衰期衰减，云端模型只负责把数字演出来。

状态按人设分桶：一个人设一本账，切角色不会串。

    python3 -m core.emotion show                   看默认人设
    python3 -m core.emotion show -p lianren        看某个人设
    python3 -m core.emotion test "抱抱"
    python3 -m core.emotion test "抱抱" -p lianren
    python3 -m core.emotion personas               列出所有人设
    python3 -m core.emotion clone yu lianren       把 yu 的账抄一份给 lianren
    python3 -m core.emotion decay
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "emotion.json"
DB_PATH = ROOT / "db" / "emotion.db"

with open(CONFIG_PATH, "r", encoding="utf-8") as f:
    CFG = json.load(f)

CHANNELS = list(CFG["channels"].keys())
LABEL = {k: v["label"] for k, v in CFG["channels"].items()}
HALF_LIFE = {k: v["half_life_min"] for k, v in CFG["channels"].items()}
POLARITY = {k: v["polarity"] for k, v in CFG["channels"].items()}

BASE = CFG["range"]["baseline"]
VMIN = CFG["range"]["min"]
VMAX = CFG["range"]["max"]
FLAT_BAND = CFG["normal"]["flat_band"]
SPREAD_MAX = CFG["normal"]["consistent_spread_max"]
DEFAULT_PERSONA = CFG.get("persona", {}).get("default", "yu")


def norm_persona(persona: str | None) -> str:
    """人设名归一：空的、全是空格的、带首尾空格的，都收成合法值。"""
    p = (persona or "").strip()
    return p or DEFAULT_PERSONA


# ---------------------------------------------------------------- 连接与建表

def connect(path: Path | str | None = None,
            check_same_thread: bool = True) -> sqlite3.Connection:
    """打开（必要时创建）数据库。

    多线程服务（core.server）要传 check_same_thread=False，否则请求换一个线程就报错；
    传了就要自己保证同一条连接不被并发写。
    """
    p = Path(path) if path else DB_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), check_same_thread=check_same_thread)
    conn.row_factory = sqlite3.Row
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    _migrate_persona(conn)
    schema = (ROOT / "db" / "emotion_schema.sql").read_text(encoding="utf-8")
    conn.executescript(schema)
    _ensure_persona(conn, DEFAULT_PERSONA)
    conn.commit()


def _migrate_persona(conn: sqlite3.Connection) -> None:
    """旧库（单行 id=1）→ 人设分桶。已经迁过就什么都不做。

    老库的 id=1 那一行归给默认人设，历史事件全部标上默认人设，
    旧表改名留档不删，出问题还能拿 before/after 对账。
    """
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "emotion_state" not in tables:
        return

    cols = [r[1] for r in conn.execute("PRAGMA table_info(emotion_state)")]
    if "persona" in cols:
        _ensure_event_persona(conn)
        _ensure_state_columns(conn)
        return

    # ---- 旧结构：先改名留档，再按新 schema 重建，最后搬数据
    if "emotion_state_legacy" in tables:
        conn.execute("DROP TABLE emotion_state_legacy")   # 上次迁到一半，旧的没用
    conn.execute("ALTER TABLE emotion_state RENAME TO emotion_state_legacy")
    conn.commit()

    schema = (ROOT / "db" / "emotion_schema.sql").read_text(encoding="utf-8")
    conn.executescript(schema)

    chs = ", ".join(CHANNELS)
    conn.execute(
        f"""INSERT OR IGNORE INTO emotion_state (persona, {chs}, updated_at, last_trigger, last_reason)
            SELECT ?, {chs}, updated_at, last_trigger, last_reason FROM emotion_state_legacy WHERE id = 1""",
        (DEFAULT_PERSONA,),
    )
    conn.commit()
    _ensure_event_persona(conn)
    _ensure_state_columns(conn)


def _ensure_state_columns(conn: sqlite3.Connection) -> None:
    """情绪定向需要的两列，老库补上。"""
    cols = [r[1] for r in conn.execute("PRAGMA table_info(emotion_state)")]
    for col, decl in (("last_neg_source", "TEXT"), ("last_neg_at", "TEXT")):
        if col not in cols:
            conn.execute(f"ALTER TABLE emotion_state ADD COLUMN {col} {decl}")
    conn.commit()


def _ensure_event_persona(conn: sqlite3.Connection) -> None:
    """事件表补 persona 列，老事件全部算默认人设的。"""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "emotion_event" not in tables:
        return
    cols = [r[1] for r in conn.execute("PRAGMA table_info(emotion_event)")]
    if "persona" not in cols:
        conn.execute(
            f"ALTER TABLE emotion_event ADD COLUMN persona TEXT NOT NULL DEFAULT '{DEFAULT_PERSONA}'"
        )
        conn.commit()


def _ensure_persona(conn: sqlite3.Connection, persona: str) -> None:
    """第一次用到某个人设时，给它在基线上开一本新账。"""
    conn.execute(
        "INSERT OR IGNORE INTO emotion_state (persona, updated_at) VALUES (?, ?)",
        (persona, datetime.now().isoformat(timespec="seconds")),
    )
    conn.commit()


# ---------------------------------------------------------------- 衰减

def _decay_one(value: float, minutes: float, half_life: float) -> float:
    """向基线回归，永远不回 0。"""
    if minutes <= 0:
        return value
    ratio = math.pow(0.5, minutes / half_life)
    return BASE + (value - BASE) * ratio


def _decayed(raw: dict, minutes: float) -> dict:
    return {c: _decay_one(raw[c], minutes, HALF_LIFE[c]) for c in CHANNELS}


def _elapsed_minutes(ts: str) -> float:
    try:
        last = datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, (datetime.now() - last).total_seconds() / 60.0)


# ---------------------------------------------------------------- 读状态

def get_state(conn: sqlite3.Connection, persona: str | None = None,
              audience: str | None = None) -> dict:
    """读指定人设的当前状态（已按流逝时间衰减，不写库）。

    audience 是"现在站在她面前的人"。传了就做情绪定向：
    负面情绪只对当事人生效，对无关的人按 spillover.damp 收着。
    不传 = 看她的真实状态（内部计算、调试用）。
    """
    p = norm_persona(persona)
    row = conn.execute("SELECT * FROM emotion_state WHERE persona = ?", (p,)).fetchone()
    if row is None:
        _ensure_persona(conn, p)
        row = conn.execute("SELECT * FROM emotion_state WHERE persona = ?", (p,)).fetchone()
    raw = {c: float(row[c]) for c in CHANNELS}
    state = _decayed(raw, _elapsed_minutes(row["updated_at"]))
    return _express(state, conn, p, audience)


def _express(state: dict, conn: sqlite3.Connection, persona: str,
             audience: str | None) -> dict:
    """真实状态 → 对眼前这个人的表现态。

    生气是生"那个人"的气，不是生所有人的气。当事人来了照原样，
    无关的人来了把攻击性收掉——但委屈、难过只收一半，
    她还是会跟别人诉苦，只是不会冲别人发火。
    """
    cfg = CFG.get("spillover", {})
    aud = (audience or "").strip()
    if not cfg.get("enabled") or not aud:
        return state

    row = conn.execute(
        "SELECT last_neg_source, last_neg_at FROM emotion_state WHERE persona = ?", (persona,)
    ).fetchone()
    if row is None:
        return state
    src, at = row["last_neg_source"], row["last_neg_at"]
    if not src or src == aud:
        return state
    if _elapsed_minutes(at) > cfg.get("window_min", 120):
        return state

    out = dict(state)
    for ch, k in cfg.get("damp", {}).items():
        if ch in out and out[ch] > BASE:
            out[ch] = BASE + (out[ch] - BASE) * k
    return out


def who_upset_her(conn: sqlite3.Connection, persona: str | None = None) -> tuple[str | None, str | None]:
    """最近一次把她惹毛的是谁、什么时候。给 CLI 和调试用。"""
    row = conn.execute(
        "SELECT last_neg_source, last_neg_at FROM emotion_state WHERE persona = ?",
        (norm_persona(persona),),
    ).fetchone()
    return (row["last_neg_source"], row["last_neg_at"]) if row else (None, None)


def _write_state(conn: sqlite3.Connection, state: dict, trigger=None, reason=None,
                 persona: str | None = None) -> None:
    p = norm_persona(persona)
    _ensure_persona(conn, p)
    cols = ", ".join(f"{c} = ?" for c in CHANNELS)
    values = [round(min(max(state[c], VMIN), VMAX), 4) for c in CHANNELS]
    conn.execute(
        f"UPDATE emotion_state SET {cols}, updated_at = ?, last_trigger = ?, last_reason = ? WHERE persona = ?",
        values + [datetime.now().isoformat(timespec="seconds"), trigger, reason, p],
    )
    conn.commit()


# ---------------------------------------------------------------- 判正常 / 找主情绪

def is_normal(state: dict) -> tuple[bool, str]:
    """清淡 = 全在基线 ±flat_band；一致 = 极差 ≤ spread_max。"""
    devs = [abs(state[c] - BASE) for c in CHANNELS]
    spread = max(state.values()) - min(state.values())

    if max(devs) <= FLAT_BAND:
        return True, "清淡"
    if spread <= SPREAD_MAX:
        return True, "一致"
    return False, "有起伏"


def analyze(state: dict) -> tuple[str | None, str | None]:
    """返回 (主导, 次要)。

    只看高于基线的项。低于基线只说明"这个情绪退下去了"，不代表她正在感到它——
    被骂完亲近掉到 0.22，那不是"她很亲近"，那是"她不亲近了"，不能当主导。
    次要情绪还必须和主导同极性，否则会出现"有点生气，还带点满足"这种自相矛盾。
    """
    ups = sorted(((c, state[c] - BASE) for c in CHANNELS), key=lambda x: -x[1])
    ups = [(c, d) for c, d in ups if d > 0.02]
    if not ups:
        return None, None

    dominant = ups[0][0]
    dom_pol = POLARITY[dominant]
    same = [(c, d) for c, d in ups[1:] if POLARITY[c] == dom_pol]
    secondary = same[0][0] if same and same[0][1] >= CFG["prompt"]["secondary_min_deviation"] else None
    return dominant, secondary


# ---------------------------------------------------------------- 触发匹配

def _negated(text: str, start: int) -> bool:
    """关键词前面紧邻的几个字里有没有否定词。不跨标点——"别说，你还真厉害" 不算否定。"""
    cfg = CFG.get("negation", {})
    if not cfg:
        return False
    prefix = text[max(0, start - cfg["window"]):start]
    prefix = re.split(r"[，。！？、；,.!?;\s~…]", prefix)[-1]
    return any(p in prefix for p in cfg["prefixes"])


def match_trigger(text: str, event_type: str = "mention") -> tuple[str, str, bool]:
    """返回 (trigger 名, 命中的词, 是否被否定)。没命中走 light_chat。"""
    text = (text or "").strip()
    best = ("light_chat", "", False)
    best_len = 0
    for name, cfg in CFG["triggers"].items():
        for kw in cfg.get("keywords", []):
            if not kw:
                continue
            pos = text.find(kw)
            if pos >= 0 and len(kw) > best_len:
                best = (name, kw, _negated(text, pos))
                best_len = len(kw)
    return best


# ---------------------------------------------------------------- 算增量

def _apply_limits(raw: dict) -> dict:
    """单通道封顶 → 死区 → 对立压制 → 总额缩放。"""
    ap = CFG["apply"]
    step = ap["per_channel_step_max"]
    total = ap["per_event_total_max"]
    dead = ap["dead_zone"]
    suppress = ap["opposite_suppress"]
    scale = ap.get("channel_step_scale", {})

    # 0. 慢变量缩放：亲近、满足这类长半衰期的，一句话推不动那么多
    raw = {c: v * scale.get(c, 1.0) for c, v in raw.items() if c in CHANNELS}

    # 1. 单通道封顶
    d = {c: max(-step, min(step, v)) for c, v in raw.items()}

    # 2. 死区
    d = {c: v for c, v in d.items() if abs(v) >= dead}

    # 3. 对立压制：一方上升，压另一方。但如果另一方本来就已经在动，不再重复惩罚
    for a, b in CFG["opposites"]:
        if d.get(a, 0) > 0 and d.get(b, 0) >= 0:
            d[b] = d.get(b, 0) - d[a] * suppress
        if d.get(b, 0) > 0 and d.get(a, 0) >= 0:
            d[a] = d.get(a, 0) - d[b] * suppress
    d = {c: v for c, v in d.items() if abs(v) >= dead}

    # 4. 总额缩放：正向和负向分开算。只有同一边的通道一起堆到过大时才压，
    #    免得"安慰"这种一正多负的事件因为负项多就被砍掉正向的那部分。
    for group in ({c: v for c, v in d.items() if v > 0},
                  {c: v for c, v in d.items() if v < 0}):
        mag = sum(abs(v) for v in group.values())
        if mag > total:
            k = total / mag
            for c in group:
                d[c] *= k

    return {c: round(v, 4) for c, v in d.items()}


# ---------------------------------------------------------------- 习惯化 / 安抚

def _habituation_factor(conn: sqlite3.Connection, trigger: str, persona: str | None = None) -> float:
    """同一 trigger 在窗口内第 n 次，增量打折。强度按 trigger 单独配。

    按人设分别算：恋人模式里被夸三次，不该让主人模式的第一次被夸先打折。
    """
    cfg = CFG.get("habituation", {})
    rules = cfg.get("rules", {})
    if trigger not in rules:
        return 1.0
    since = (datetime.now() - timedelta(minutes=cfg["window_min"])).isoformat(timespec="seconds")
    n = conn.execute(
        "SELECT COUNT(*) FROM emotion_event WHERE trigger = ? AND persona = ? AND ts >= ?",
        (trigger, norm_persona(persona), since),
    ).fetchone()[0]
    return 1.0 / (1.0 + rules[trigger] * n)


def prepare_deltas(trigger: str, state: dict, habituation: float = 1.0, negated: bool = False) -> dict:
    """trigger → 原始增量 → 否定翻转 → 限幅 → 安抚 → 习惯化。"""
    cfg = CFG["triggers"][trigger]
    raw = dict(cfg.get("deltas", {}))

    if negated:
        k = CFG.get("negation", {}).get("flip_factor", 0.8)
        raw = {c: -v * k for c, v in raw.items()}

    d = _apply_limits(raw)

    # 安抚是"撤回"，不是"新增情绪"，放在预算之外单独削。
    # 否则它要和新增的负项抢那 0.20 的额度，一句只削掉 18%，怎么哄都哄不回来。
    if cfg.get("kind") == "positive":
        step = CFG["apply"]["per_channel_step_max"]
        for ch, ratio in CFG.get("soothe", {}).get("ratios", {}).items():
            excess = state.get(ch, BASE) - BASE
            if excess > 0:
                d[ch] = round(max(-step, d.get(ch, 0.0) - excess * ratio), 4)

    if habituation < 1.0:
        d = {c: round(v * habituation, 4) for c, v in d.items()}
        d = {c: v for c, v in d.items() if abs(v) >= 0.001}

    return d


def _is_duplicate(conn: sqlite3.Connection, trigger: str, text: str,
                  persona: str | None = None) -> bool:
    """同一句话在冷却时间内重复投递，直接丢掉。也按人设算。"""
    sec = CFG["apply"].get("cooldown_sec", 0)
    if sec <= 0 or not text:
        return False
    since = (datetime.now() - timedelta(seconds=sec)).isoformat(timespec="seconds")
    row = conn.execute(
        "SELECT 1 FROM emotion_event WHERE trigger = ? AND matched_text = ? AND persona = ? AND ts >= ? LIMIT 1",
        (trigger, text[:200], norm_persona(persona), since),
    ).fetchone()
    return row is not None


# ---------------------------------------------------------------- 写一次事件

def apply_event(conn: sqlite3.Connection, source_id: str = "", event_type: str = "mention",
                trigger: str | None = None, text: str = "",
                persona: str | None = None) -> dict:
    """处理一句话：匹配 → 冷却 → 习惯化 → 算增量 → 写库 → 记流水。"""
    p = norm_persona(persona)
    before = get_state(conn, p)

    if trigger is None:
        trigger, matched, negated = match_trigger(text, event_type)
    else:
        matched, negated = "", False

    cfg = CFG["triggers"].get(trigger)
    if not cfg:
        return {"trigger": None, "deltas": {}, "state": before, "note": "未知 trigger"}

    if _is_duplicate(conn, trigger, text, p):
        return {
            "trigger": trigger, "label": cfg.get("label"), "matched": matched,
            "skipped": "cooldown", "deltas": {}, "state": before,
            "normal": is_normal(before)[0], "dominant": analyze(before)[0],
            "secondary": analyze(before)[1], "prompt": render_prompt(_express(before, conn, p, source_id)),
        }

    habituation = _habituation_factor(conn, trigger, p)
    deltas = prepare_deltas(trigger, before, habituation, negated)

    if not deltas:
        return {
            "trigger": trigger, "label": cfg.get("label"), "matched": matched,
            "skipped": "no_delta", "deltas": {}, "state": before,
            "normal": is_normal(before)[0], "dominant": analyze(before)[0],
            "secondary": analyze(before)[1], "prompt": render_prompt(_express(before, conn, p, source_id)),
        }

    after = {}
    for c in CHANNELS:
        after[c] = min(max(before[c] + deltas.get(c, 0.0), VMIN), VMAX)

    normal, reason = is_normal(after)
    dominant, secondary = analyze(after)

    _write_state(conn, after, trigger, cfg.get("label", trigger), p)

    # 记下是谁把她惹毛的：负面净增够大才算数，一句轻轻的"算了"不该记仇
    neg_up = sum(v for c, v in deltas.items() if POLARITY[c] == "negative" and v > 0)
    if source_id.strip() and neg_up >= CFG.get("spillover", {}).get("record_min", 0.03):
        conn.execute(
            "UPDATE emotion_state SET last_neg_source = ?, last_neg_at = ? WHERE persona = ?",
            (source_id.strip(), datetime.now().isoformat(timespec="seconds"), p),
        )

    conn.execute(
        """INSERT INTO emotion_event
           (ts, persona, source_id, event_type, trigger, matched_text, deltas,
            before_state, after_state, dominant, secondary, is_normal)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            datetime.now().isoformat(timespec="seconds"),
            p, source_id, event_type, trigger, text[:200],
            json.dumps(deltas, ensure_ascii=False),
            json.dumps({c: round(before[c], 3) for c in CHANNELS}, ensure_ascii=False),
            json.dumps({c: round(after[c], 3) for c in CHANNELS}, ensure_ascii=False),
            dominant, secondary, 1 if normal else 0,
        ),
    )
    conn.commit()

    view = _express(after, conn, p, source_id)

    return {
        "trigger": trigger,
        "label": cfg.get("label"),
        "matched": matched,
        "negated": negated,
        "persona": p,
        "audience": source_id.strip(),
        "habituation": round(habituation, 3),
        "deltas": deltas,
        "state": after,
        "view": view,
        "normal": normal,
        "reason": reason,
        "dominant": dominant,
        "secondary": secondary,
        "prompt": render_prompt(view),
    }


# ---------------------------------------------------------------- 渲染

def _degree(dev: float) -> str:
    if dev >= CFG["prompt"]["strong_deviation"]:
        return "很"
    if dev >= 0.09:
        return "有点"
    return ""


def render_prompt(state: dict) -> str:
    """把八维翻译成一段可注入的提示。正常就返回空串。

    情绪只有一个作用：调语气、调做事风格。它不写事实、不改结论、不动人设。
    本体说一句「现在有点生气」够了，剩下的全部交给 modulate 的两个出口。
    """
    normal, _ = is_normal(state)
    if normal and not CFG["prompt"]["say_normal"]:
        return ""

    from .modulate import render as modulate  # 延迟导入，避免启动期互相依赖

    m = modulate(state)
    dominant, secondary = analyze(state)

    if not dominant:
        # 没有任何一项高于基线，但整体已经不平 —— 那是"低平"，不是"有情绪"
        if normal:
            return ""
        head = "情绪很低，提不起劲"
    else:
        head = f"{_degree(state[dominant] - BASE)}{LABEL[dominant]}"
        if secondary:
            head += f"，还带点{LABEL[secondary]}"

    body = m["prompt"] if m["prompt"] else CFG["prompt"]["suffix"]
    return f"（现在{head}。{body}）"


def describe_state(state: dict) -> str:
    return "  ".join(f"{LABEL[c]} {state[c]:.2f}" for c in CHANNELS)


# ---------------------------------------------------------------- 衰减落库

def decay_now(conn: sqlite3.Connection, persona: str | None = None) -> dict:
    p = norm_persona(persona)
    state = get_state(conn, p)
    _write_state(conn, state, None, None, p)
    return state


def list_personas(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT persona FROM emotion_state ORDER BY persona")]


# ---------------------------------------------------------------- CLI

def _pop_opt(argv: list[str], names: tuple[str, ...]) -> tuple[str | None, list[str]]:
    """摘掉 names 里的任意一个带值选项，返回 (值, 剩余参数)。"""
    out, val, i = [], None, 0
    while i < len(argv):
        a = argv[i]
        if a in names:
            if i + 1 >= len(argv):
                raise SystemExit(f"用法: {a} <值>")
            val, i = argv[i + 1], i + 2
        elif any(a.startswith(n + "=") for n in names):
            val, i = a.split("=", 1)[1], i + 1
        else:
            out.append(a)
            i += 1
    return val, out


def _pop_persona(argv: list[str]) -> tuple[str | None, list[str]]:
    """从参数里摘掉 -p/--persona。"""
    return _pop_opt(argv, ("-p", "--persona"))


def cmd_show(persona: str | None = None, audience: str | None = None) -> None:
    conn = connect()
    p = norm_persona(persona)
    state = get_state(conn, p, audience)
    normal, reason = is_normal(state)
    dom, sec = analyze(state)
    src, at = who_upset_her(conn, p)

    print(f"人设: {p}" + (f"    视角: {audience}" if audience else "    视角: 真实状态"))
    if src:
        mark = "（就是眼前这个人）" if src == (audience or "").strip() else "（不是眼前这个人，已收着）"
        print(f"最近惹她: {src} @ {at} {mark if audience else ''}")
    print(describe_state(state))
    print(f"判定: {'正常' if normal else '非正常'}（{reason}）")
    if dom:
        print(f"主导: {LABEL[dom]}    次要: {LABEL[sec] if sec else '无'}")
    from .modulate import render as modulate, describe
    m = modulate(state)
    print(describe(m["values"]).split(chr(10))[0].strip())
    print(describe(m["values"]).split(chr(10))[1].strip())
    print(f"注入: {render_prompt(state) if render_prompt(state) else '（空，不注入）'}")


def cmd_test(text: str, event_type: str = "mention", persona: str | None = None,
             source: str = "cli") -> None:
    conn = connect()
    r = apply_event(conn, source, event_type, None, text, persona)

    print(f"\n> {text}   [{r.get('persona')}]  说话人: {source}")
    tag = f"  触发: {r['trigger']}（{r.get('label')}）"
    if r.get("matched"):
        tag += f"  命中: 「{r['matched']}」"
    if r.get("negated"):
        tag += "  [否定，已翻转]"
    print(tag)

    if r.get("skipped"):
        print(f"  跳过: {r['skipped']}")
        print(f"  状态: {describe_state(r['state'])}")
        return

    hab = r.get("habituation", 1.0)
    hab_note = f"  [习惯化 ×{hab}]" if hab < 1.0 else ""
    print(f"  实际增量: {r['deltas']}{hab_note}")
    print(f"  状态: {describe_state(r['state'])}")
    print(f"  判定: {'正常' if r['normal'] else '非正常'}（{r['reason']}）")
    print(f"  主导: {LABEL[r['dominant']] if r['dominant'] else '-'}"
          f"    次要: {LABEL[r['secondary']] if r['secondary'] else '-'}")
    print(f"  注入: {r['prompt'] if r['prompt'] else '（空，不注入）'}")


def cmd_decay(persona: str | None = None) -> None:
    conn = connect()
    targets = [norm_persona(persona)] if persona else list_personas(conn)
    print(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] 衰减完成（{len(targets)} 个人设）")
    for p in targets:
        print(f"  {p}: " + describe_state(decay_now(conn, p)))


def _wipe_for_test(persona: str | None = None) -> None:
    """测试用：清空该人设的事件并把八通道打回基线。

    只重置数值不清事件，会让 20 秒冷却把下一条测试挡掉，
    所以两件事必须一起做。只清这个人设的，不动别人的账。
    """
    p = norm_persona(persona)
    conn = connect()
    conn.execute("DELETE FROM emotion_event WHERE persona = ?", (p,))
    conn.commit()
    _write_state(conn, {c: BASE for c in CHANNELS}, None, "测试重置", p)


def cmd_reset(persona: str | None = None) -> None:
    conn = connect()
    p = norm_persona(persona)
    # 事件表不清，20 秒冷却会把重置后的第一次触发直接挡掉，表现成"改了没反应"
    conn.execute("DELETE FROM emotion_event WHERE persona = ?", (p,))
    conn.commit()
    _write_state(conn, {c: BASE for c in CHANNELS}, None, "手动重置", p)
    print(f"已把 [{p}] 重置到基线 0.3")
    print(describe_state(get_state(conn, p)))


def cmd_init(persona: str | None = None) -> None:
    conn = connect()
    p = norm_persona(persona)
    print(f"已建库: {DB_PATH if DB_PATH.exists() else '（路径异常）'}")
    print(f"人设: {p}")
    print(describe_state(get_state(conn, p)))


def cmd_personas() -> None:
    conn = connect()
    rows = conn.execute(
        "SELECT persona, updated_at, last_reason FROM emotion_state ORDER BY persona"
    ).fetchall()
    print(f"共 {len(rows)} 个人设（默认 {DEFAULT_PERSONA}）\n")
    for r in rows:
        state = get_state(conn, r["persona"])
        dom, _ = analyze(state)
        src, at = who_upset_her(conn, r["persona"])
        mark = " ←默认" if r["persona"] == DEFAULT_PERSONA else ""
        print(f"[{r['persona']}]{mark}")
        print(f"  {describe_state(state)}")
        print(f"  主导: {LABEL[dom] if dom else '-'}   最后变化: {r['last_reason'] or '-'}")
        if src:
            print(f"  最近惹她: {src} @ {at}")
    print("\n切换: 调用时传 persona=<名字>，CLI 用 -p <名字>")
    print("新建: 传一个没见过的名字就自动开户，从基线 0.3 开始")


def cmd_clone(src: str, dst: str) -> None:
    """把一个人设的账原样抄给另一个人设。只在确认两人确实同一状态时才用。"""
    conn = connect()
    s, d = norm_persona(src), norm_persona(dst)
    if s == d:
        print("源和目标同名，不用抄")
        return
    state = get_state(conn, s)
    _write_state(conn, state, None, f"从 {s} 复制", d)
    print(f"已把 [{s}] 的当前状态抄到 [{d}]")
    print(describe_state(get_state(conn, d)))



def cmd_check() -> int:
    """自检：不动库，只验不变量。"""
    import configparser  # noqa: F401
    ok = fail = 0

    def case(name, cond):
        nonlocal ok, fail
        if cond:
            ok += 1
        else:
            fail += 1
            print("✗", name)

    chans = CFG["channels"]
    keys = list(chans.keys())
    labels = [c.get("label", k) for k, c in chans.items()]
    case("八条通道", len(keys) == 8)
    case("没有紧张", "紧张" not in labels)
    case("有忧郁", "忧郁" in labels)

    base = CFG["range"]["baseline"]
    case("基线 0.30", abs(base - 0.30) < 1e-9)

    lo, hi = CFG["range"]["min"], CFG["range"]["max"]
    case("下限 0.01", abs(lo - 0.01) < 1e-9)
    case("上限 0.90", abs(hi - 0.90) < 1e-9)

    # 衰减的是偏离量，不是数值：半衰期走完，偏离只剩一半，也就是 0.30+0.30*0.5
    case("一个半衰期偏离减半", abs(_decay_one(0.6, 120, 120) - 0.45) < 1e-6)
    case("衰减不过冲", _decay_one(0.30, 10000, 120) >= lo - 1e-9)

    st = {k: base for k in keys}
    case("基线算正常", is_normal(st)[0] is True)
    st["anger"] = 0.8
    case("生气算有起伏", is_normal(st)[0] is False)
    case("主导判得出", analyze(st)[0] == "anger")

    full = {k: 0.95 for k in keys}
    case("顶格也不越界", all(v <= hi + 1e-9 for v in _apply_limits(full).values()))

    print(f"{ok}/{ok + fail} 通过")
    return 0 if fail == 0 else 1


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 1

    persona, rest = _pop_persona(argv[1:])
    audience, rest = _pop_opt(rest, ("--to",))
    source, rest = _pop_opt(rest, ("--from", "-s"))
    cmd = rest[0] if rest else "show"
    if cmd == "check":
        return cmd_check()
    if cmd == "show":
        cmd_show(persona, audience)
    elif cmd == "init":
        cmd_init(persona)
    elif cmd == "decay":
        cmd_decay(persona)
    elif cmd == "reset":
        cmd_reset(persona)
    elif cmd == "personas":
        cmd_personas()
    elif cmd == "clone":
        if len(rest) < 3:
            print("用法: python3 -m core.emotion clone <源人设> <目标人设>")
            return 1
        cmd_clone(rest[1], rest[2])
    elif cmd == "test":
        if len(rest) < 2:
            print('用法: python3 -m core.emotion test "一句话" [-p 人设] [-s 说话人]')
            return 1
        cmd_test(" ".join(rest[1:]), persona=persona, source=source or "cli")
    elif cmd == "test-all":
        p = norm_persona(persona)
        for s in [
            "你可真厉害，太聪明了",
            "你怎么这么笨啊",
            "闭嘴吧你，烦不烦",
            "抱抱，别难过了",
            "快点快点，来不及了",
        ]:
            _wipe_for_test(p)
            cmd_test(s, persona=p, source=source or "cli")
        print("\n最终: " + describe_state(get_state(connect(), p)))
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
