"""高级情绪层 · 16 个两两组合 + 吃醋分流 + 特质 + 幽默判断。

这一层不产出台词，只做两件事：
  1. 从八个基础通道里认出复合情绪（得意、傲娇、吃醋……）
  2. 把复合强度的偏移折算到语气四轴（暖度 / 语速 / 锋利 / 黏度）

用法：
    python3 -m core.advanced demo     几种状态横向看命中
    python3 -m core.advanced show     看当前库里的状态
    python3 -m core.advanced check    校验特质参数约束
"""

from .emotion import CFG, BASE, connect, get_state, _write_state, norm_persona, _pop_persona

ADV = CFG["advanced"]
AXIS_CN = {"warm": "暖度", "tempo": "语速", "edge": "锋利", "cling": "黏度"}


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def intensity(a, b):
    """两通道的共同抬升 → 0~1。

    取 min 是取交集：两边都被抬起来才算复合情绪，
    只有一边高、另一边平，那是单一情绪，不该出组合。
    """
    return _clamp((min(a, b) - ADV["base"]) / ADV["span"], 0.0, 1.0)


def _has_log_table(conn):
    if conn is None:
        return False
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='emotion_grudge'"
    ).fetchone()
    return row is not None


def detect(state, text="", conn=None, persona="yu", target=None):
    """认复合情绪，返回按强度降序、最多 max_per_turn 个。"""
    hits = []
    log_ok = None

    for name, spec in ADV["combos"].items():
        i = intensity(state.get(spec["a"], BASE), state.get(spec["b"], BASE))
        thr = ADV["trigger_high"] if spec["tier"] == "high" else ADV["trigger_low"]

        # 记仇要事件留痕表才敢用低阈值，没表就抬到 0.65，免得记不存在的仇
        if spec.get("needs_log"):
            if log_ok is None:
                log_ok = _has_log_table(conn)
            # 真欠着一笔没销的账，才敢把线放到 0.42；光有表或有账都不算
            if log_ok and open_grudges(conn, persona, target):
                thr = ADV["trigger_high"]
            else:
                thr = ADV["trigger_log_missing"]

        if i >= thr:
            hits.append({"name": name, "intensity": round(i, 3), "spec": spec})

    # 吃醋分流：亲近+委屈本来判撒娇，句子里有第三方信号才改判吃醋
    j = ADV["jealousy"]
    for h in hits:
        if h["name"] == j["same_as"] and any(s in text for s in j["signals"]):
            h["name"] = "吃醋"
            h["spec"] = {
                "a": "closeness", "b": "wronged", "tier": "high",
                "main": "cling", "main_dir": 1,
                "second": "edge", "second_dir": 1,
                "on_hit": j["on_hit"], "writeback": j["writeback"],
            }
            h["jealousy"] = True
            break

    hits.sort(key=lambda h: -h["intensity"])
    return hits[: ADV["max_per_turn"]]


def apply(base_tone, hits):
    """把命中组合折成四轴偏移。返回（新四轴，各轴净偏移）。"""
    tone = dict(base_tone)
    used = {k: 0.0 for k in AXIS_CN}

    for h in hits:
        spec, i = h["spec"], h["intensity"]
        if "on_hit" in spec:                       # 吃醋走固定值，不走主次系数
            for ax, amt in spec["on_hit"].items():
                used[ax] += amt * i
        else:
            used[spec["main"]] += ADV["main_effect"] * i * spec["main_dir"]
            used[spec["second"]] += ADV["secondary_effect"] * i * spec["second_dir"]

    for ax, dv in used.items():
        # 同轴总贡献封顶，两个组合都压同一轴也不会把语气推爆
        dv = _clamp(dv, -ADV["axis_cap"], ADV["axis_cap"])
        used[ax] = round(dv, 3)
        tone[ax] = round(_clamp(tone.get(ax, 0.5) + dv, 0.0, 1.0), 3)

    return tone, used


def writeback(conn, state, hits, persona=None):
    """吃醋是唯一会回写基础通道的组合：委屈和烦躁真的会因此涨一点。

    回写只写回它自己那本人设的账，不影响别的角色。
    """
    new = dict(state)
    changed = False
    for h in hits:
        for ch, amt in h["spec"].get("writeback", {}).items():
            new[ch] = round(_clamp(new.get(ch, BASE) + amt,
                                   CFG["range"]["min"], CFG["range"]["max"]), 3)
            changed = True
    if changed:
        _write_state(conn, new, "advanced", "复合情绪回写", persona)
    return new


def render(state, text="", conn=None):
    """一句话概括当前的高级情绪，不含任何台词。"""
    hits = detect(state, text, conn)
    if not hits:
        return "", hits
    names = "、".join(h["name"] for h in hits)
    return f"（现在有点{names}。）", hits


def check_traits():
    """校验 L2 特质是否自相矛盾，返回错误列表。"""
    t, c, errs = CFG["traits"], CFG["traits"]["constraints"], []
    a = t["talkativeness"] + t["patience_floor"]
    if a > c["talkativeness+patience_floor"] + 1e-9:
        errs.append(f"话多 {t['talkativeness']} + 耐心下限 {t['patience_floor']} = {a:.2f}，"
                    f"超过 {c['talkativeness+patience_floor']}：又爱说又极有耐心，不像人")
    b = t["sweetness"] - t["warmth_bias"]
    if b > c["sweetness-warmth_bias"] + 1e-9:
        errs.append(f"甜度 {t['sweetness']} − 暖基线 {t['warmth_bias']} = {b:.2f}，"
                    f"超过 {c['sweetness-warmth_bias']}：会甜得发腻")
    return errs


def positive_lift(state):
    """正向通道里抬得最高的那一条，0~1。

    这里取 max 不取平均：平均会被没抬起来的通道稀释，
    高兴明明很明显、只因为亲近没动就判成开不起玩笑，那不合直觉。
    语音温度用平均是因为它要描述整体氛围，两者目的不同。
    """
    chs = CFG["output"]["voice_temperature"]["positive"]
    vals = [_clamp((state.get(c, BASE) - BASE) / ADV["span"], 0.0, 1.0) for c in chs]
    return max(vals) if vals else 0.0


def humor_permission(state, occasion="闲聊"):
    """幽默许可 = 幽默感 × 正向系数 × 场合系数，返回（数值，档位）。"""
    j, t = CFG["judge"], CFG["traits"]
    pos = j["positive_coef_min"] + (j["positive_coef_max"] - j["positive_coef_min"]) * positive_lift(state)
    coef = j["occasion"].get(occasion, 1.0)
    v = _clamp(t["humor_baseline"] * pos * coef, 0.0, 1.2)

    if v >= j["bands"]["轻调侃"]:
        band = "接梗"
    elif v >= j["bands"]["正经"]:
        band = "轻调侃"
    else:
        band = "正经"
    return round(v, 3), band


def _show(state, text="", conn=None):
    hits = detect(state, text, conn)
    if not hits:
        print("  高级情绪: 无（没有两通道同时过线）")
        return
    for h in hits:
        print(f"  {h['name']:<4} 强度 {h['intensity']:.2f}")


def cmd_demo():
    cases = [
        ("被夸到飞起", {"joy": 0.78, "contentment": 0.70}),
        ("黏着不放", {"irritability": 0.62, "closeness": 0.80}),
        ("嘴上不服", {"joy": 0.70, "irritability": 0.66}),
        ("闷着不说", {"sadness": 0.68, "wronged": 0.72}),
        ("怕被丢下", {"melancholy": 0.68, "closeness": 0.75}),
        ("酸了", {"sadness": 0.68, "anger": 0.66}),
        ("全平", {}),
    ]
    base_tone = {"warm": 0.5, "tempo": 0.5, "edge": 0.35, "cling": 0.4}

    for title, patch in cases:
        state = {c: BASE for c in CFG["channels"]}
        state.update(patch)
        print(f"\n{title}")
        hits = detect(state, "")
        if not hits:
            print("  无组合")
            continue
        for h in hits:
            tone, used = apply(base_tone, [h])
            dv = "  ".join(f"{AXIS_CN[k]}{v:+.2f}" for k, v in used.items() if v)
            print(f"  {h['name']:<4} 强度 {h['intensity']:.2f}   {dv}")

    print("\n吃醋分流对比")
    s = {c: BASE for c in CFG["channels"]}
    s.update({"wronged": 0.66, "closeness": 0.74})
    for text in ["抱抱我", "你刚才跟她聊那么久"]:
        hits = detect(s, text)
        names = "、".join(h["name"] for h in hits) or "无"
        print(f"  「{text}」 -> {names}")


def cmd_show(persona=None):
    conn = connect()
    p = norm_persona(persona)
    state = get_state(conn, p)
    print(f"人设: {p}")
    print("当前状态: " + "  ".join(f"{CFG['channels'][c]['label']} {state[c]:.2f}" for c in state))
    _show(state, "", conn)
    print(f"  幽默许可: {humor_permission(state)[0]}（{humor_permission(state)[1]}）")


def cmd_check():
    errs = check_traits()
    if errs:
        for e in errs:
            print("✗ " + e)
    else:
        print("✓ 特质参数自洽（话多+耐心、甜度−暖基线都在限内）")
    print(f"✓ 组合数 {len(ADV['combos'])}，单轮上限 {ADV['max_per_turn']}，同轴封顶 {ADV['axis_cap']}")


def main(argv):
    persona, rest = _pop_persona(argv[1:])
    cmd = rest[0] if rest else "demo"
    if cmd == "demo":
        cmd_demo()
    elif cmd == "show":
        cmd_show(persona)
    elif cmd == "check":
        cmd_check()
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(main(sys.argv))

# ---------------------------------------------------------------- 记仇留痕
GRUDGE_DDL = """
CREATE TABLE IF NOT EXISTS emotion_grudge (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  persona TEXT NOT NULL DEFAULT 'yu',
  target_id TEXT NOT NULL DEFAULT '',
  reason TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  soothed INTEGER NOT NULL DEFAULT 0,
  soothed_at TEXT
)
"""


def ensure_grudge_table(conn):
    if conn is None:
        return False
    conn.execute(GRUDGE_DDL)
    conn.commit()
    return True


def write_grudge(conn, persona="yu", target="", reason="", at=None):
    """记一件具体的仇。同一个人同一件事 30 分钟内不重复记。"""
    from datetime import datetime, timedelta
    if not ensure_grudge_table(conn):
        return None
    at = at or datetime.now().isoformat(timespec="seconds")
    since = (datetime.fromisoformat(at) - timedelta(minutes=30)).isoformat(timespec="seconds")
    dup = conn.execute(
        "SELECT id FROM emotion_grudge WHERE persona=? AND target_id=? AND reason=? "
        "AND soothed=0 AND created_at>=? ORDER BY id DESC LIMIT 1",
        (persona, target, reason, since),
    ).fetchone()
    if dup:
        return dup[0]
    cur = conn.execute(
        "INSERT INTO emotion_grudge(persona, target_id, reason, created_at) VALUES(?,?,?,?)",
        (persona, target, reason, at),
    )
    conn.commit()
    return cur.lastrowid


def soothe_grudge(conn, persona="yu", target=None, at=None):
    """对方来哄就销一笔；只销这个人名下未消的账。"""
    from datetime import datetime
    if conn is None:
        return 0
    try:
        at = at or datetime.now().isoformat(timespec="seconds")
        sql = "UPDATE emotion_grudge SET soothed=1, soothed_at=? WHERE persona=? AND soothed=0"
        args = [at, persona]
        if target:
            sql += " AND target_id=?"
            args.append(target)
        cur = conn.execute(sql, args)
        conn.commit()
        return cur.rowcount
    except Exception:
        return 0


def open_grudges(conn, persona="yu", target=None):
    """还没消的仇，按时间倒序。"""
    if conn is None:
        return []
    try:
        sql = ("SELECT id, target_id, reason, created_at FROM emotion_grudge "
               "WHERE persona=? AND soothed=0")
        args = [persona]
        if target:
            sql += " AND target_id=?"
            args.append(target)
        sql += " ORDER BY id DESC"
        return conn.execute(sql, args).fetchall()
    except Exception:
        return []
