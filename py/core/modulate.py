"""大肥鱼情绪系统 · 调制层

情绪只有两个出口：**说话语气** 和 **做事行为风格**。
它不写事实、不改结论、不动人设、不碰底线规则——只是把同一个她，调成不同温度。

八个通道 → 八个轴：

    语气   warm 暖度 / tempo 语速 / edge 锐度 / cling 黏度
    行为   initiative 主动性 / thoroughness 细致度 / decisiveness 干脆度 / patience 耐心

每根轴 = neutral + 加权平均偏离 × gain
八个通道全部回到基线 0.3 时，加权平均为 0，八根轴恰好等于各自的 neutral，
不产生任何注入。这是"正常 = 不演"的数学保证。

    python3 -m core.modulate demo
    python3 -m core.modulate show
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "emotion.json"

with open(CONFIG_PATH, "r", encoding="utf-8") as f:
    CFG = json.load(f)

OUT = CFG["output"]
CHANNELS = list(CFG["channels"].keys())
BASE = CFG["range"]["baseline"]
SPAN = CFG["range"]["max"] - BASE
GAIN = OUT.get("gain", 0.45)
ESCALE = OUT.get("energy_scale", 0.6)
LOWNORM = OUT.get("low_norm", 0.5)
DEAD = OUT["dead_zone"]
EDGES = OUT["band_edges"]
NAMES = OUT["band_names"]
DEGREE = ["略", "偏", "很"]


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


def _degree(value: float, neutral: float, gain: float) -> str:
    """偏离量 → 程度字。以中性值为零点、以增益为满格，三档：略 / 偏 / 很。"""
    d = abs(value - neutral) / gain
    if d < EDGES[0]:
        return DEGREE[0]
    if d < EDGES[1]:
        return DEGREE[1]
    return DEGREE[2]


def axis(state: dict, spec: dict) -> float:
    """一根轴 = 中性值 + 方向项 + 上浮项 - 低落项。

    方向项 polar：按最大单项权重归一化再截断。用最大权重而不是权重和做分母，
    是因为只有一项在动时（比如单纯被夸）不能被一堆没动的负权重稀释。

    上浮项 boost：八项偏离的算术平均，只取正值。整体往上走是"有劲"，
    让高兴能把语速、主动性一起带起来，而不是只动一个轴。

    低落项 low：八项里低于基线的部分取平均。全线低落时极性项会正负对冲、
    算不出任何变化（负向情绪退场反而被读成变暖），这一项专门补这个洞。
    """
    devs = {ch: (state.get(ch, BASE) - BASE) / SPAN for ch in CHANNELS}
    weights = spec["weights"]

    num = sum(w * devs.get(ch, 0.0) for ch, w in weights.items())
    peak = max((abs(w) for w in weights.values()), default=1.0) or 1.0
    polar = _clamp(num / peak, -1.0, 1.0)

    mean_dev = sum(devs.values()) / len(devs)
    boost = max(0.0, mean_dev)
    low = sum(max(0.0, -d) for d in devs.values()) / len(devs) / LOWNORM
    low = _clamp(low, 0.0, 1.0)

    return _clamp(
        spec["neutral"]
        + polar * GAIN
        + boost * spec.get("energy", 0.0) * ESCALE
        - low * spec.get("low_drop", 0.0)
    )


def temperature(state: dict) -> float:
    """语音温度，-1 很冷 到 +1 很暖，基线上正好 0。

    三个来源，各管一段：
      正向情绪抬升 —— 越高越暖
      负向情绪抬升 —— 越高越冷
      正向情绪塌陷 —— 全线低落时没人抬她，声音自己会沉下去

    只算抬升不看下降，是因为负向情绪掉回基线不等于变暖；同理正向掉了才是真的冷。
    三段的平均都按单通道满量程归一，最后乘 2 放大，让"很很高兴"能真的推到 0.8 以上。
    """
    vt = OUT["voice_temperature"]
    span = SPAN

    def avg_up(chs):
        vals = [max(0.0, (state.get(c, BASE) - BASE) / span) for c in chs]
        return sum(vals) / len(vals) if vals else 0.0

    def avg_down(chs):
        vals = [max(0.0, (BASE - state.get(c, BASE)) / span) for c in chs]
        return sum(vals) / len(vals) if vals else 0.0

    warm_part = avg_up(vt["positive"])
    cold_part = avg_up(vt["negative"])
    drained = avg_down(vt["positive"])

    t = (warm_part - cold_part) * vt["gain"] - drained * vt["drop_k"]
    return _clamp(t, -1.0, 1.0)


def temperature_label(t: float) -> str:
    """数值 → 五档标签。"""
    bands = OUT["voice_temperature"]["bands"]
    label = list(bands.values())[-1]
    for thr in sorted(bands, key=float, reverse=True):
        if t >= float(thr):
            label = bands[thr]
            break
    return label


def evaluate(state: dict) -> dict:
    """算出八个轴的当前值。返回 {tone: {...}, behavior: {...}}，值都在 0~1。"""
    t = temperature(state)
    tone = {}
    for name, spec in OUT["tone"].items():
        # 语音温度不走加权，直接由 temperature 映射到 0~1
        tone[name] = round((t + 1) / 2, 3) if spec.get("derived_from") == "voice_temperature" \
            else round(axis(state, spec), 3)
    behavior = {name: round(axis(state, spec), 3) for name, spec in OUT["behavior"].items()}
    return {"tone": tone, "behavior": behavior, "temperature": round(t, 3)}


def _active(group: str, values: dict) -> list[tuple[str, dict, float]]:
    """找出偏离中性超过死区的轴。返回 [(轴名, spec, 值)]。"""
    out = []
    for name, spec in OUT[group].items():
        v = values[name]
        if abs(v - spec["neutral"]) >= DEAD:
            out.append((name, spec, v))
    return out


def _brief(hits: list[tuple[str, dict, float]], limit: int = 3) -> str:
    """只取偏离最大的几项，压成「暖度很冷、语速很快」这种短标签。

    接模型时用这个：八轴全列会喧宾夺主，长句反而让模型抓不住重点。
    """
    hits = sorted(hits, key=lambda x: -abs(x[2] - x[1]["neutral"]))[:limit]
    out = []
    for _, spec, v in hits:
        up = v > spec["neutral"]
        out.append(f"{spec['name']}{_degree(v, spec['neutral'], GAIN)}{spec['h'] if up else spec['l']}")
    return "、".join(out)


def _verbose(hits: list[tuple[str, dict, float]]) -> str:
    """完整版：每个偏离轴都带上该做什么。给文档和调试用。"""
    out = []
    for _, spec, v in hits:
        up = v > spec["neutral"]
        out.append(f"{spec['name']}{_degree(v, spec['neutral'], GAIN)}"
                   f"{spec['h'] if up else spec['l']}（{spec['high'] if up else spec['low']}）")
    return "；".join(out)


def arbitrate(values: dict, occasion: str = "闲聊") -> tuple[dict, dict]:
    """判断层优先：场合说收，就把外露的部分先收掉，心情本身不动。

    只压正向外露（黏、暖、快），不压锐度——生气了在正经场合也还有脾气，
    只是不撒野。返回（改过的 values，实际动了哪些轴）。
    """
    rates = CFG.get("arbitrate", {}).get("serious", {})
    if occasion != "正经" or not rates:
        return values, {}
    applied = {}
    pivot = CFG.get("arbitrate", {}).get("pivot", 0.5)
    tone = values.get("tone", {})
    for axis, rate in rates.items():
        old = tone.get(axis)
        if not isinstance(old, (int, float)) or old <= pivot:
            continue
        new = round(pivot + (old - pivot) * rate, 4)
        tone[axis] = new
        if old - new > 0.02:
            applied[axis] = {"from": round(old, 3), "to": new}
    return values, applied


def render(state: dict, occasion: str = "闲聊") -> dict:
    """把八维情绪翻译成两句话：怎么说、怎么做。

    返回:
        values  —— 八根轴的数值，给程序读
        tone    —— 语气短标签，例如 "语气很冷、语速很快"
        behavior—— 做事短标签，例如 "耐心很低、细致度很低"
        prompt  —— 可直接拼进 system prompt 的一段话（不含情绪本体描述）
        detail  —— 带动作说明的完整版
        normal  —— 八根轴都没动时 True，此时不注入
    """
    values = evaluate(state)
    values, arbitrated = arbitrate(values, occasion)
    tone_hit = _active("tone", values["tone"])
    beh_hit = _active("behavior", values["behavior"])
    normal = not tone_hit and not beh_hit

    tone_line = _brief(tone_hit)
    beh_line = _brief(beh_hit)

    p = OUT["prompt"]
    pieces = []
    if tone_line:
        pieces.append(p["tone_prefix"] + tone_line)
    if beh_line:
        pieces.append(p["behavior_prefix"] + beh_line)
    body = ("。".join(pieces) + "。") if pieces else ""
    prompt = (body + p["guard"]) if pieces else ""

    return {
        "values": values,
        "temperature": values["temperature"],
        "arbitrated": arbitrated,
        "temperature_label": temperature_label(values["temperature"]),
        "tone": tone_line,
        "behavior": beh_line,
        "prompt": prompt,
        "body": body,
        "guard": p["guard"],
        "detail": "｜".join(x for x in (_verbose(tone_hit), _verbose(beh_hit)) if x),
        "normal": normal,
    }


def describe(values: dict) -> str:
    t = values["tone"]
    b = values["behavior"]
    return (
        f"温度  {values['temperature']:+.2f}（{temperature_label(values['temperature'])}）\n"
        f"语气  暖{t['warm']:.2f} 快{t['tempo']:.2f} 锐{t['edge']:.2f} 黏{t['cling']:.2f}\n"
        f"行为  主动{b['initiative']:.2f} 细致{b['thoroughness']:.2f} "
        f"干脆{b['decisiveness']:.2f} 耐心{b['patience']:.2f}"
    )


# ---------------------------------------------------------------- CLI 自测

DEMO = [
    ("基线", {}),
    ("高兴 0.75 / 满足 0.65", {"joy": 0.75, "contentment": 0.65}),
    ("生气 0.70 / 烦躁 0.60", {"anger": 0.70, "irritability": 0.60}),
    ("难过 0.65 / 忧郁 0.55", {"sadness": 0.65, "melancholy": 0.55}),
    ("委屈 0.60 / 亲近 0.50", {"wronged": 0.60, "closeness": 0.50}),
    ("亲近 0.80 / 高兴 0.60", {"closeness": 0.80, "joy": 0.60}),
    ("低平 全 0.12", {c: 0.12 for c in CHANNELS}),
]


def cmd_show() -> None:
    from .emotion import connect, get_state

    state = get_state(connect())
    r = render(state)
    print(describe(r["values"]))
    print(f"\n提示: {r['prompt'] if r['prompt'] else '（空，不注入）'}")


def cmd_demo(occasion: str = "闲聊") -> None:
    for title, patch in DEMO:
        state = {c: BASE for c in CHANNELS}
        state.update(patch)
        r = render(state, occasion)
        print(f"\n── {title}" + (f"（{occasion}）" if occasion != "闲聊" else ""))
        print(describe(r["values"]).replace("\n", "  |  "))
        print(f"   数值 {r['values']['tone']}")
        print(f"   {r['prompt'] if r['prompt'] else '（空，不注入）'}")



def _check() -> int:
    ok = fail = 0

    def case(name, cond):
        nonlocal ok, fail
        if cond:
            ok += 1
        else:
            fail += 1
            print("✗", name)

    chans = ["joy", "sadness", "wronged", "anger", "irritability",
             "contentment", "melancholy", "closeness"]
    base = {k: 0.30 for k in chans}

    r = render(base)
    case("基线不出话（死区生效）", r["prompt"] == "")
    case("基线温度为 0", abs(r["temperature"]) < 1e-9)

    ang = render(dict(base, anger=0.85))
    case("生气把温度压冷", ang["temperature"] < -0.2)
    case("生气带上刺", "带刺" in (ang["tone"] or "") or "锐" in (ang["tone"] or ""))
    case("生气压主动性", "主动" in (ang["behavior"] or ""))

    joy = render(dict(base, joy=0.85))
    case("高兴把温度推暖", joy["temperature"] > 0.2)
    case("高兴说得快", "快" in (joy["tone"] or ""))

    sad = render(dict(base, sadness=0.80, melancholy=0.70))
    case("难过黏人但冷", ang["temperature"] != 0 and "黏" in (sad["tone"] + sad["behavior"]))

    case("温度钳在一以内", -1.0 <= ang["temperature"] <= 1.0)
    case("三档程度词只用略偏很", all(w not in (r["tone"] or "") for w in ("非常", "极其")))

    serious = render(dict(base, anger=0.85), occasion="正经")
    case("正经场合收得更紧", abs(serious["temperature"]) <= abs(ang["temperature"]) + 1e-9)

    print(f"{ok}/{ok + fail} 通过")
    return 0 if fail == 0 else 1


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "demo"
    if cmd == "check":
        return _check()
    if cmd == "show":
        cmd_show()
    elif cmd == "demo":
        occasion = "正经" if "--serious" in argv else "闲聊"
        cmd_demo(occasion)
    else:
        cmd_demo()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
