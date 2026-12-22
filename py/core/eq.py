"""情商层 · 读对方要什么，只出开关，不出句子。

位置：情绪层之后、开口之前。它不改任何情绪数值，只回答三件事：

    这一句是在要什么（态度 / 方案 / 接住 / 闲聊）
    这一轮该怎么接（先接后答、只接不解决、直接答……）
    自己该收着什么（带火时压锐度、对方冷淡时降语量、正事关幽默）

用法：
    python3 -m core.eq check           自检：二十五个测试句 + 六条硬约束
    python3 -m core.eq demo            二十句测试集，看分类与开关
    python3 -m core.eq test "我是不是很没用"   单句
    python3 -m core.eq test "我是不是很没用" --hot 0.8   自己正在生气时怎么接
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

with open(ROOT / "config" / "emotion.json", "r", encoding="utf-8") as f:
    CFG = json.load(f)

EQ = CFG.get("eq", {})
BASE = CFG["range"]["baseline"]

# 每一类意图对应的回答形状。全部是"怎么说"，没有任何一句现成台词。
SHAPES = {
    "态度": {
        "reply_shape": "先否后问",
        "advice": False,
        "empathy_first": True,
        "max_followup": 1,
        "how": "他问的是自己行不行，不是问事实。先把他那句自我评价顶回去，再问一句发生了什么；这轮不给建议、不列条。",
    },
    "方案": {
        "reply_shape": "直接答",
        "advice": True,
        "empathy_first": False,
        "max_followup": 1,
        "how": "他要的是能用的东西。先给结论和步骤，别铺垫；需要澄清就只问一个最关键的点。",
    },
    "接住": {
        "reply_shape": "只接不解决",
        "advice": False,
        "empathy_first": True,
        "max_followup": 1,
        "how": "他是在倒东西，不是在求助。这轮先接住，不要给方案、不要讲道理、不要追问第二句。",
    },
    "闲聊": {
        "reply_shape": "自由",
        "advice": False,
        "empathy_first": False,
        "max_followup": 1,
        "how": "没有特别诉求，正常聊。",
    },
}

MIXED_HOW = "他一边在倒情绪一边在问事。先接一句，紧接着把方案给出来，两件事不能只做一件。"

# 质问：被指责、被追问行踪、被质疑在乎不在乎。要的是一个说法，不是解释。
ACCUSE_SHAPE = {
    "reply_shape": "先认后说",
    "advice": False,
    "empathy_first": True,
    "max_followup": 1,
    "how": "他在要一个说法，不是在问事实。先认下让他不舒服的那件事，一句话说完；不反问、不算账、不解释第二句。认完就停。",
}

# 拒绝：做不到或不该做。硬撑是最伤关系的答法。
REFUSE_SHAPE = {
    "reply_shape": "明说不给",
    "advice": False,
    "empathy_first": False,
    "max_followup": 0,
    "how": "这件事做不到或不该做。直接说不，一句话讲清；给一个能做的替代；只道一次歉，不反复解释、不绕圈子。",
}

# 冲她来的：叫她闭嘴、嫌她烦、让她滚。这不是倒苦水，是发话到她身上。
HURT_SHAPE = {
    "reply_shape": "先别赔笑",
    "advice": False,
    "empathy_first": False,
    "max_followup": 0,
    "how": "这句是冲你来的，不是在倒苦水。你可以不高兴、可以顶一句、也可以先不应，"
           "但别急着认错，也别反过来哄他。",
}

HURT_PATTERNS = [
    r"闭嘴",
    r"你(真|好|太|怎么这么)?烦(人|死)?",
    r"别(烦|吵|烦我|说了)",
    r"(滚|爬)开?",
    r"受不了你",
    r"你懂个(屁|啥)",
    r"少(说|废话)",
]

REPAIR_HOW = (
    "上一轮说错了。先认，再直接给改后的内容；不解释为什么会错，"
    "不说第二次对不起，不反问对方是不是理解错了。"
)

RELATION_HOW = {
    "owner": "",
    "acquainted": "对方是熟人：可以开玩笑但不过界，可以问一句，不追问第二次。",
    "stranger": "对方是不熟的人：玩笑收着，不撒娇、不粘、不追问私事、不用昵称。",
}


def _first(patterns, text: str):
    for p in patterns:
        m = re.search(p, text)
        if m:
            return m.group(0)
    return None


def _comfort_hit(text: str):
    for w in EQ.get("comfort", {}).get("words", []):
        if w and w in text:
            return w
    return None


def _is_short(msg: str) -> bool:
    t = (msg or "").strip()
    if not t:
        return False
    if len(t) <= EQ.get("short_reply_max_chars", 5):
        return True
    return t in EQ.get("short_reply_tokens", [])


TEASE_PATTERNS = [
    r"(哈+|嘿+|呵+|嘻+)[^，。！？]{0,6}(笨|傻|憨|菜|呆)",
    r"你(真|好|太|怎么这么)(笨|傻|憨|菜|呆)",
    r"(笨|傻|憨|菜)(死|得|到)了",
    r"你个(笨蛋|憨憨|傻子|菜鸡)",
]


def teased(text: str) -> str | None:
    """他是在逗你，不是在骂你。分不开这两件，她要么太玻璃心，要么没脾气。"""
    t = (text or "").strip()
    if not t:
        return None
    for p in TEASE_PATTERNS:
        m = re.search(p, t)
        if m:
            return m.group(0)
    return None


def classify(text: str) -> dict:
    """这句话在要什么。优先级：质问 > 态度 > 方案 > 接住 > 闲聊。"""
    t = (text or "").strip()
    if not t:
        return {"intent": "闲聊", "subtype": None, "matched": None,
                "mixed": False, "note": "空输入"}

    acc = _first(EQ.get("accuse", {}).get("patterns", []), t)
    att = _first(EQ.get("attitude", {}).get("patterns", []), t)
    adv = _first(EQ.get("advice", {}).get("patterns", []), t)
    com = _comfort_hit(t)

    if acc:
        intent, subtype, matched = "态度", "质问", acc
    elif att:
        intent, subtype, matched = "态度", "求确认", att
    elif adv:
        intent, subtype, matched = "方案", None, adv
    elif com:
        intent, subtype, matched = "接住", None, com
    else:
        intent, subtype, matched = "闲聊", None, None

    # 一边倒情绪一边问事：两件都要做，但顺序不能反。
    # 只在「方案」里成立——求确认时那句「烦」是自我评价，不是倒情绪。
    hurt = _first(HURT_PATTERNS, t)
    if hurt and intent != "态度":
        intent, subtype, matched = "态度", "被嫌弃", hurt
    elif hurt:
        subtype, matched = "被嫌弃", hurt

    if intent == "闲聊" and teased(t):
        subtype = "调侃"

    mixed = bool(com) and intent == "方案"
    return {
        "intent": intent,
        "subtype": subtype,
        "matched": matched,
        "mixed": mixed,
        "comfort_word": com,
        "teased": teased(t),
        "note": "先接后答" if mixed else (
            HURT_SHAPE["reply_shape"] if subtype == "被嫌弃" else
            ACCUSE_SHAPE["reply_shape"] if subtype == "质问" else SHAPES[intent]["reply_shape"]),
    }


def constrain(state: dict, intent: str, recent: list[str] | None = None,
              occasion: str = "闲聊", relation: str | None = None,
              can: bool = True) -> dict:
    """自己该收着什么。返回一组上限/降档，不给台词。"""
    cons: dict = {}

    # 零、对谁说话。同一句话对主人和生人不能是一个尺度。
    lv = _relation_level(relation)
    cons["relation"] = lv["_name"]
    cons["jest_scale"] = lv.get("jest_scale", 1.0)
    cons["followup_cap"] = lv.get("max_followup", 2)
    if lv["_name"] != "owner":
        cons["distance"] = RELATION_HOW[lv["_name"]]

    # 一、带火不撒给求助的人。情绪可以挂在脸上，不能泼到正经事上。
    from .style import S as _S, resolve as _resolve

    hot_ch = max(("anger", "irritability"), key=lambda c: state.get(c, BASE))
    hot = state.get(hot_ch, BASE)
    sour_at = float(_S["sour_at"])

    # 幽默许可不自己定标准，直接问抽象因子层放不放行。一处配置，一个闸门。
    st = _resolve(state, occasion, relation)
    cons["jest_scale"] = 1.0 if st["gates"].get("loosen") else float(
        _S.get("lock_jest", 0.3))
    cons["jest_source"] = "style.loosen"

    if hot >= sour_at:
        cons["hot"] = round(hot, 2)
        cons["hot_reason"] = "自己这轮带着火，玩笑先收着"

    if hot >= float(EQ.get("anger_suppress_at", 0.65)) and intent in ("方案", "态度"):
        cons["edge_cap"] = EQ.get("edge_cap", 0.55)
        cons["edge_reason"] = (
            f"自己{'生气' if hot_ch == 'anger' else '烦躁'} {hot:.2f}，"
            f"但对方在问正事，锐度压到 {cons['edge_cap']:.2f} 以下，不把火撒过去"
        )

    # 二、连着两条敷衍，就别再追问了，语量也降下来
    if recent and len(recent) >= 2 and all(_is_short(m) for m in recent[-2:]):
        cons["volume"] = "降"
        cons["max_followup"] = 0
        cons["volume_reason"] = "对方连着两句都是短回复，这一轮少说、不问"

    # 三、正事场合，幽默许可压到两成
    if occasion == "正经":
        cons["humor_scale"] = EQ.get("serious_humor_scale", 0.2)

    # 四、上一轮被指出说错了：认、改，不辩解
    if recent and _is_repair(recent[-1]):
        cons["repair"] = True
        cons["max_followup"] = 1

    # 五、这件事做不到或不该做：明说，不硬撑
    if not can:
        cons["refuse"] = True
        cons["max_followup"] = 0

    return cons


def _relation_level(relation: str | None) -> dict:
    cfg = EQ.get("relation", {})
    name = relation or cfg.get("default", "owner")
    levels = cfg.get("levels", {})
    lv = dict(levels.get(name) or levels.get(cfg.get("default", "owner")) or {})
    lv["_name"] = name if name in levels else cfg.get("default", "owner")
    return lv


def _is_repair(msg: str) -> bool:
    return bool(_first(EQ.get("repair", {}).get("patterns", []), msg or ""))


def render(intent: str, mixed: bool, cons: dict, subtype: str | None = None) -> str:
    """把开关翻成一段行为指令。只说怎么做，不给任何一句现成的话。"""
    if cons.get("repair"):
        pieces = [REPAIR_HOW]
    elif cons.get("refuse"):
        pieces = [REFUSE_SHAPE["how"]]
    elif subtype == "质问":
        pieces = [ACCUSE_SHAPE["how"]]
    elif subtype == "被嫌弃":
        pieces = [HURT_SHAPE["how"]]
    else:
        pieces = [MIXED_HOW if mixed else SHAPES[intent]["how"]]

    if cons.get("distance"):
        pieces.append(cons["distance"])
    if "edge_cap" in cons:
        pieces.append(cons["edge_reason"] + "。")
    if cons.get("volume") == "降":
        pieces.append(cons["volume_reason"] + "。")
    if "humor_scale" in cons:
        pieces.append("这是正事，别开玩笑。")

    return "（" + "".join(pieces) + "）"


def analyze(text: str, state: dict, recent: list[str] | None = None,
            occasion: str = "闲聊", relation: str | None = None,
            can: bool = True, thread=None, who: str | None = None,
            scope: str | None = None, memory: bool = False) -> dict:
    """一次完整的判断。state 传的是"对眼前这个人"的表现态。

    scope 是会话标识：同一个 thread 实例服务多个群/多个窗口时必须传，
    否则 A 群说的话会被当成 B 群的前文，她会接着别人家的话题往下答。

    memory=True 时，把"他之前在别处说过什么"拼进提示——记得，但不把那边的
    火气当这边的火气。默认关，老行为不变。
    """
    if not EQ.get("enabled", True):
        return {"intent": None, "prompt": "", "enabled": False}

    c = classify(text)
    cons = constrain(state, c["intent"], recent, occasion, relation, can)
    shape = dict(SHAPES[c["intent"]])
    if c["subtype"] == "质问":
        shape = dict(ACCUSE_SHAPE)
    if c["subtype"] == "被嫌弃":
        shape = dict(HURT_SHAPE)
    if cons.get("repair"):
        shape = {"reply_shape": "认了再改", "advice": True,
                 "empathy_first": False, "max_followup": 1, "how": REPAIR_HOW}
    if cons.get("refuse"):
        shape = dict(REFUSE_SHAPE)
    if c["mixed"] and not cons.get("repair") and not cons.get("refuse"):
        shape["reply_shape"] = "先接后答"
        shape["advice"] = True
        shape["empathy_first"] = True

    mf = shape["max_followup"]
    # 对主人闲聊时可以多问一句，别的类不放开——接住多问就成审问了
    if cons.get("relation") == "owner" and c["intent"] == "闲聊":
        mf = 2
    if "max_followup" in cons:
        mf = cons["max_followup"]
    if "followup_cap" in cons:
        mf = min(mf, cons["followup_cap"])
    shape["max_followup"] = mf

    out = {
        "intent": c["intent"],
        "subtype": c["subtype"],
        "matched": c["matched"],
        "mixed": c["mixed"],
        "relation": cons.get("relation"),
        "reply_shape": shape["reply_shape"],
        "advice": shape["advice"],
        "empathy_first": shape["empathy_first"],
        "max_followup": shape["max_followup"],
        "constraints": cons,
        "teased": c.get("teased"),
        "prompt": render(c["intent"], c["mixed"], cons, c["subtype"]),
        "enabled": True,
    }

    # 多轮走向：只有传了线才判，不传就是老样子，单句独立
    if thread is not None:
        from . import turns as _turns
        out = _turns.attach(out, thread.judge(text, who, c["intent"], scope=scope))
    if memory and thread is not None:
        said = thread.brief(scope=scope, who=who)
        if said:
            out["prompt"] = out["prompt"] + said
            out["memory"] = said
    return out


# ---------------------------------------------------------------- CLI

CASES = [
    # 要态度（质问）
    ("你怎么不回我消息", "态度"),
    ("你今天怎么这么晚", "态度"),
    ("你是不是不爱我了", "态度"),
    ("你怎么又这样", "态度"),
    ("你到底去哪了", "态度"),
    # 要态度（求确认）
    ("我是不是很没用", "态度"),
    ("你觉得我这个人怎么样", "态度"),
    ("是不是我太烦人了", "态度"),
    ("我这样是不是很奇怪", "态度"),
    ("我是不是有点矫情", "态度"),
    # 要方案
    ("这个报错怎么解决", "方案"),
    ("我该不该换手机", "方案"),
    ("帮我看看这个配置哪里错了", "方案"),
    ("软件打不开，没反应", "方案"),
    ("要不要现在就去办", "方案"),
    # 要接住
    ("今天好累啊", "接住"),
    ("烦死了", "接住"),
    ("最近压力好大，撑不住了", "接住"),
    ("有点委屈", "接住"),
    ("我不想说话，好难受", "接住"),
    # 闲聊
    ("在吗", "闲聊"),
    ("今天天气不错", "闲聊"),
    ("我刚吃完饭", "闲聊"),
    ("哈哈哈", "闲聊"),
    ("晚安", "闲聊"),
]


def cmd_thread() -> None:
    from . import turns as _turns
    state = {c: BASE for c in CFG["channels"]}
    state["anger"] = 0.62
    for title, script in _turns.DEMO:
        print(f"\n── {title}")
        th = _turns.Thread()
        for row in script:
            who, text = row[0], row[1]
            r = analyze(text, state, [], "闲聊", "owner", True, th, who)
            shape = r.get("reply_shape") or ""
            print(f"   {who} 「{text}」")
            print(f"     走向 {r.get('turn_state')} 第 {r.get('turn_repeat')} 次"
                  f" | 形状 {shape} | 追问 {r.get('max_followup')}")
            # 对方说的话没有「她的形状」，只有她自己出的形状才算认没认错
            th.push(who, text, r.get("intent"), shape if who not in ("主人", "路人") else None)


def cmd_test(text: str, hot: float = 0.3, recent: str = "",
             relation: str = "owner", can: bool = True) -> None:
    state = {c: BASE for c in CFG["channels"]}
    state["anger"] = hot
    rec = [x for x in re.split(r"[|,，]", recent) if x.strip()] if recent else None
    r = analyze(text, state, rec, relation=relation, can=can)
    print(f"\n> {text}")
    print(f"  判定: {r['intent']}"
          + (f"（{r['subtype']}，命中「{r['matched']}」）" if r["subtype"]
             else (f"（命中「{r['matched']}」）" if r["matched"] else ""))
          + ("  [先接后答]" if r["mixed"] else ""))
    print(f"  关系: {r['relation']}")
    print(f"  形状: {r['reply_shape']}  给建议: {'是' if r['advice'] else '否'}"
          f"  追问上限: {r['max_followup']}")
    print(f"  开关: {r['constraints'] if r['constraints'] else '无额外约束'}")
    print(f"  指令: {r['prompt']}")


def cmd_demo() -> None:
    state = {c: BASE for c in CFG["channels"]}
    ok = 0
    print(f"{len(CASES)} 句测试集（自己处于基线，不带火）\n")
    for text, want in CASES:
        r = analyze(text, state)
        hit = r["intent"] == want
        ok += hit
        mark = "✓" if hit else "✗"
        sub = f"·{r['subtype']}" if r["subtype"] else ""
        print(f"{mark} {text:<22} → {r['intent']}{sub:<6} {r['reply_shape']:<6}"
              + ("  [先接后答]" if r["mixed"] else ""))

    print(f"\n命中 {ok}/{len(CASES)}")

    print("\n带火时（生气 0.80，对方在问正事）")
    hot = {c: BASE for c in CFG["channels"]}
    hot["anger"] = 0.80
    for text in ["这个报错怎么解决", "我是不是很没用"]:
        r = analyze(text, hot)
        print(f"  {text} → 锐度上限 {r['constraints'].get('edge_cap')}")

    print("\n对方连着两句敷衍")
    r = analyze("在干嘛", state, recent=["嗯", "哦"])
    print(f"  语量 {r['constraints'].get('volume')}  追问上限 {r['max_followup']}")

    print("\n同一句话，换个人（关系不同，尺度不同）")
    for rel, tag in [("owner", "主人"), ("acquainted", "熟人"), ("stranger", "生人")]:
        r = analyze("在干嘛呢", state, relation=rel)
        print(f"  {tag:<4} {r['reply_shape']:<6} 追问上限 {r['max_followup']}"
              f"  玩笑 {r['constraints'].get('jest_scale')}")

    print("\n被指出说错了（上一轮是「你刚才说错了」）")
    r = analyze("那我重新弄一下", state, recent=["你刚才说错了"])
    print(f"  {r['reply_shape']}  追问上限 {r['max_followup']}  修复 {r['constraints'].get('repair')}")

    print("\n做不到的时候（can=False）")
    r = analyze("帮我把这篇论文写了", state, can=False)
    print(f"  {r['reply_shape']}  追问上限 {r['max_followup']}")
    print(f"  {r['prompt']}")



def cmd_check() -> int:
    """自检：二十五个测试句分得对，几条硬约束不破。"""
    ok = fail = 0

    def case(name, cond):
        nonlocal ok, fail
        if cond:
            ok += 1
        else:
            fail += 1
            print("✗", name)

    for text, want in CASES:
        got = classify(text)["intent"]
        case(f"分类 {text} → {want}（实得 {got}）", got == want)

    low = {"joy": .3, "sadness": .3, "wronged": .3, "anger": .3,
           "irritability": .3, "contentment": .3, "melancholy": .3,
           "closeness": .45}

    hot = dict(low, anger=.85, irritability=.8)
    a = analyze("今天好累啊", hot)
    case("带火时不嬉皮笑脸", a["constraints"]["jest_scale"] <= 0.6)

    a = analyze("今天好累啊", low, recent=["嗯", "哦"])
    case("对方连着短回复就少说", a["constraints"]["volume"] == "降")

    a = analyze("我是不是很没用", low)
    case("求确认不照着回答", a["advice"] is False)

    a = analyze("这个报错怎么解决", low)
    case("问方案就给方案", a["advice"] is True)

    case("分得出逗和骂", classify("哈哈哈你好笨啊")["teased"] is not None)
    case("真骂不当逗", classify("闭嘴吧你，烦不烦")["teased"] is None)
    case("叫人闭嘴算冲她来", classify("闭嘴吧你，烦不烦")["subtype"] == "被嫌弃")
    case("被嫌弃不赔笑", analyze("闭嘴吧你", low)["reply_shape"] == "先别赔笑")
    case("逗当成闲聊接", classify("哈哈你好笨")["intent"] == "闲聊")

    a = analyze("哈哈哈", low)
    case("闲聊不硬塞道理", a["reply_shape"] != "只接不解决" or a["empathy_first"] is False)

    a = analyze("今天好累啊", low, relation="stranger")
    case("生人不撒娇", a["constraints"]["jest_scale"] <= 0.5)

    a = analyze("今天好累啊", low, can=False)
    case("做不到就明说不硬撑", a["constraints"].get("refuse") is True)

    a = analyze("你怎么不回我消息", low)
    case("质问要正面回", a["intent"] == "态度")

    total = ok + fail
    print(f"{ok}/{total} 通过")
    return 0 if fail == 0 else 1


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "demo"
    if cmd == "thread":
        cmd_thread()
    elif cmd == "demo":
        cmd_demo()
    elif cmd == "check":
        return cmd_check()
    elif cmd == "test":
        if len(argv) < 3:
            print('用法: python3 -m core.eq test "一句话" '
                  '[--hot 0.8] [--recent "嗯|哦"] [--relation owner|acquainted|stranger] [--no]')
            return 1
        text, hot, recent, relation, can = argv[2], 0.3, "", "owner", True
        for i, a in enumerate(argv):
            if a == "--hot" and i + 1 < len(argv):
                hot = float(argv[i + 1])
            if a == "--recent" and i + 1 < len(argv):
                recent = argv[i + 1]
            if a == "--relation" and i + 1 < len(argv):
                relation = argv[i + 1]
            if a == "--no":
                can = False
        cmd_test(text, hot, recent, relation, can)
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
