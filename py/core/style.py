"""大肥鱼情绪系统 · 风格层：抽象因子

一个 0–1 的标量，管这一轮能有多不正经。它不出任何一句台词，只给两样东西：
一个数值，和一份「这轮可以怎么整」的手法单。

    abstract   荒诞度 —— 句式松、敢夸张、接梗不解释
    tease      串人度 —— 敢拿他刚说的话开涮（默认跟着 abstract 走）

两条硬线写在代码里，不随因子放开：
    一，串的是他说的话和眼下的处境，不碰长相、家人、收入这些动不了的东西
    二，损完要接住，不能撂下就走

手法单是"怎么做"，不是"说什么"：谐音、错位、夸张、反手、自嘲、模仿。
一句现成台词都不存。这是和固定口头禅的分界线。

    python3 -m core.style demo
    python3 -m core.style check
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "emotion.json"

with open(CONFIG_PATH, "r", encoding="utf-8") as f:
    CFG = json.load(f)

S = CFG["style"]
MOVES = S["moves"]
OURS = ("anger", "wronged", "sadness")


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


def resolve(state: dict | None = None, occasion: str = "闲聊",
            relation: str = "owner", base: float | None = None) -> dict:
    """算出这一轮的抽象度与串人度，并记下每一步是谁压的、谁抬的。

    顺序是：起点 → 场合 → 关系 → 情绪。场合最硬，情绪只能在这之后微调。
    串人度从抽象度派生，再按关系打折：对生人不串，心里不痛快也不串。
    """
    state = state or {}
    lv = float(S["base"] if base is None else base)
    trail: list[str] = []
    locked = occasion == "正经"

    if locked:
        lv = 0.0
        trail.append("正经场合归零并锁死")
    else:
        cap = float(S["caps"].get(relation, 0.4))
        if lv > cap:
            lv = cap
            trail.append(f"关系 {relation} 封顶 {cap:g}")

    sour = max(float(state.get(k, 0.0)) for k in OURS)
    if sour >= float(S["sour_at"]):
        before = lv
        lv = min(lv, float(S["sour_cap"]))
        if lv < before:
            trail.append(f"负面 {sour:.2f} 收到 {lv:g}")
        else:
            trail.append(f"负面 {sour:.2f}，本就不高")
    elif (not locked
          and float(state.get("closeness", 0.0)) >= float(S["warm_closeness"])
          and float(state.get("joy", 0.0)) >= float(S["warm_joy"])):
        before = lv
        lv = min(lv + float(S["warm_bonus"]), float(S["max"]))
        trail.append(f"亲近加暖 +{lv - before:.2f}")
        if (float(state.get("closeness", 0.0)) >= float(S["warm_closeness2"])
                and float(state.get("joy", 0.0)) >= float(S["warm_joy2"])):
            before2 = lv
            lv = min(lv + float(S["warm_bonus2"]), float(S["max"]))
            trail.append(f"更亲近再加 +{lv - before2:.2f}")
        cap2 = float(S["caps"].get(relation, 0.4))
        if lv > cap2:
            lv = cap2
            trail.append(f"加暖后重新封顶 {cap2:g}")

    lv = round(_clamp(lv), 3)
    ratio = float(S["tease_ratio"].get(relation, 0.8))
    tease = round(min(lv * ratio, float(S["tease_cap"])), 3)
    if locked or sour >= float(S["sour_at"]):
        tease = 0.0
        trail.append("串人度归零")

    gates = {name: lv >= float(line) for name, line in S["gates"].items()}
    return {"level": lv, "tease": tease, "gates": gates, "trail": trail}


def label(level: float) -> str:
    for upper, name in S["labels"]:
        if level < upper:
            return name
    return S["labels"][-1][1]


def _moves(level: float, tease: float) -> list[str]:
    """按档位给手法，最多三条。给的是路子，不是句子。

    日常档就带上谐音和反手——正常人说笑话不是从"放开"才开始的。
    放开档起学舌优先，因为学人说话是最不像机灵、最像真人的那一下。
    """
    if level < 0.25:
        return []
    if level < 0.45:
        return [MOVES["反手"], MOVES["谐音"]]
    if level < 0.70:
        out = [MOVES["学舌"], MOVES["谐音"], MOVES["夸张"], MOVES["自嘲"]]
        if tease >= 0.3:
            out.append(MOVES["错位"])
        return out[:3]
    out = [MOVES["学舌"], MOVES["错位"], MOVES["夸张"], MOVES["反手"], MOVES["模仿"]]
    return out[:3]


def _body(level: float, tease: float) -> str:
    """导演说戏的口吻：给方向、给力度、给刹车，不给现成的话。"""
    if level < 0.25:
        return "照平常说，句子完整，不玩梗。"
    if level < 0.45:
        base = "他说啥就接啥，顺手拐一句。"
        if tease >= 0.30:
            base += "可以拿他刚说的开涮。"
        return base
    if level < 0.70:
        base = "可以贫：学他腔调、谐音拐弯，挑一样。梗不解释，说完就过。"
        if tease >= 0.30:
            base += "可以拿他刚说的开涮。"
        return base
    return ("放开整：学他说话的样子，再叠一个错位或者夸到离谱。"
            "一处转折就够，梗只给一个，接不上就停。")


def render(state: dict | None = None, occasion: str = "闲聊",
           relation: str = "owner", base: float | None = None) -> dict:
    """给调用方一段可直接拼进提示的词，外加数值。"""
    r = resolve(state, occasion, relation, base)
    lv, tease = r["level"], r["tease"]
    body = _body(lv, tease)
    moves = _moves(lv, tease)

    voice = S.get("voice", "") if lv >= float(S["gates"]["voice"]) else ""
    echo = ""

    parts = []
    if voice:
        parts.append(voice)
    parts.append(body)
    if echo:
        parts.append(echo)
    if moves:
        parts.append("手法：" + "；".join(moves) + "。")
    guard = S["guard"] if lv >= float(S["gates"]["loosen"]) else ""
    if guard:
        parts.append(guard)
    prompt = "".join(parts)

    return {
        "level": lv,
        "tease": tease,
        "label": label(lv),
        "gates": r["gates"],
        "trail": r["trail"],
        "moves": moves,
        "prompt": prompt,
        "body": body,
        "voice": voice,
        "echo": echo,
        "guard": guard,
        "silent": lv < 0.02,
    }


def append_to(prompt: str, **kw) -> str:
    """接在情绪段和情商段后面。正经场合返回原串，一个字符都不加。"""
    r = render(**kw)
    if r["silent"] or not prompt:
        return prompt
    return prompt + r["prompt"]


# ---------------------------------------------------------------- CLI 自测

def _st(**patch) -> dict:
    base = {k: 0.30 for k in CFG["channels"]}
    base.update(patch)
    return base


DEMO = [
    ("日常基线", _st(), "闲聊", "owner"),
    ("放开：亲近 0.65 / 高兴 0.55", _st(closeness=0.65, **{"joy": 0.55}), "闲聊", "owner"),
    ("整活：亲近 0.85 / 高兴 0.75", _st(closeness=0.85, **{"joy": 0.75}), "闲聊", "owner"),
    ("生人（同样心情）", _st(closeness=0.85, **{"joy": 0.75}), "闲聊", "stranger"),
    ("熟人", _st(), "闲聊", "acquainted"),
    ("生气 0.72", _st(anger=0.72), "闲聊", "owner"),
    ("正经场合 + 心情好", _st(closeness=0.85, **{"joy": 0.75}), "正经", "owner"),
]


def cmd_demo() -> None:
    for title, state, occ, rel in DEMO:
        r = render(state, occ, rel)
        print(f"\n── {title}（{occ}／{rel}）")
        print(f"   抽象 {r['level']:.2f}｜串人 {r['tease']:.2f}｜{r['label']}"
              f"｜松{r['gates']['loosen'] and '开' or '关'}"
              f" 夸{r['gates']['hyperbole'] and '开' or '关'}"
              f" 不解释{r['gates']['no_explain'] and '开' or '关'}")
        print(f"   过程 {'；'.join(r['trail']) if r['trail'] else '原样'}")
        print(f"   指令 {r['prompt']}")


def cmd_check() -> int:
    ok = True

    def case(name, cond):
        nonlocal ok
        print(("  ✓ " if cond else "  ✗ ") + name)
        ok = ok and cond

    a = render(_st(), "正经", "owner")
    case("正经场合归零", a["level"] == 0.0 and a["silent"])
    case("正经不串人", a["tease"] == 0.0)
    b = render(_st(), "闲聊", "stranger")
    case("生人封顶 0.20", abs(b["level"] - S["caps"]["stranger"]) < 1e-6)
    case("生人不串人", b["tease"] == 0.0)
    c = render(_st(anger=0.72), "闲聊", "owner")
    case("生气高时收到 0.10 以内", c["level"] <= S["sour_cap"] + 1e-6)
    case("生气不串人", c["tease"] == 0.0)
    d = render(_st(closeness=0.85, **{"joy": 0.75}), "闲聊", "owner")
    case("亲近高时抬到 0.70 以上", d["level"] >= 0.70)
    case("整活档打开不解释", d["gates"]["no_explain"])
    case("整活档会串人", d["tease"] >= 0.35)
    m = render(_st(closeness=0.65, **{"joy": 0.55}), "闲聊", "owner")
    case("放开档可达（0.45–0.70）", 0.45 <= m["level"] < 0.70)
    case("整活档给三条手法", len(d["moves"]) == 3)
    case("收档不给手法", len(a["moves"]) == 0)
    e = render(_st(), "闲聊", "owner")
    case("日常落在 0.25–0.45", 0.25 <= e["level"] < 0.45)
    f = append_to("情绪段。", state=_st(), occasion="正经")
    case("正经档不追加任何字", f == "情绪段。")
    k = append_to("情绪段。", state=_st(), occasion="闲聊", relation="stranger")
    case("生人档注入不玩梗", "不玩梗" in k)
    q = append_to("情绪段。", state=_st(closeness=0.85, **{"joy": 0.75}), occasion="闲聊")
    case("整活档注入手法单", "手法：" in q and "学他的用词" in q)
    case("日常档就说人话", "说人话" in append_to("x。", state=_st(), occasion="闲聊"))
    case("整活档必带学舌", "学他说话的样子" in q)

    # 谐音这条的命门是不点破：拐完就走。谁把"不点破"删了，这里当场红。
    case("谐音不许点破", "不点破" in MOVES["谐音"])
    case("谐音拐完接着走", "接着往下说" in MOVES["谐音"])
    case("夸张不用感叹号撑", "感叹号" in MOVES["夸张"])
    print("\n  " + ("全部通过" if ok else "有失败项"))
    return 0 if ok else 1


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "demo"
    if cmd == "check":
        return cmd_check()
    cmd_demo()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
