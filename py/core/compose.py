"""把系统提示压短：人设放到最后，规则压到最前，一段不超过一百二十字。

为什么要这么做：原来那一版把「别端着、别给方案、别讲道理、别追问第二句」
一大串指令接在人设后面，模型看到最后一眼全是禁令，注意力全花在别犯错上，
出来的话就礼貌、正确、没脾气。指令越靠后越有分量，人设才是该被压的最后一根。

用法：

    from core.compose import compose
    r = b.turn(text, ...)
    system = compose(persona_text, r)     # 直接给模型当 system

没给人设就退化成只给规则，不报错。
"""

from __future__ import annotations

# 每一条都只留「怎么说话」，不留「不许什么」
SHAPES = {
    "只接不解决": "先接住，别给方案。",
    "解释": "说清就行，别绕。",
    "安抚": "先让他缓下来。",
    "追问": "问一句就够，别连问。",
    "反驳": "说不，给出理由。",
    "认同": "认下，别找补。",
}

LOOSE = {
    "正经": "正经点，别玩。",
    "日常": "松一点，能拐一句。",
    "放开": "放开玩，可以损他。",
}


def slim(r: dict) -> str:
    """从 turn 的结果里只抽真正改说话的那几条。"""
    out = []

    shape = r.get("reply_shape")
    if shape:
        out.append(SHAPES.get(shape, "按他这句话的意思接。"))

    tone = (r.get("tone") or "").strip()
    beh = (r.get("behavior") or "").strip()
    if tone or beh:
        bits = "；".join(x for x in (tone, beh) if x)
        out.append("语气：" + bits + "。")

    out.append(LOOSE.get(r.get("label"), "松一点。"))

    life = r.get("life") or {}
    if life.get("mode") == "睡":
        out.append("你在睡，被吵醒，只说一句。")
    elif life.get("mode") == "忙":
        out.append("你正忙，回得短。")

    return "".join(out)


def compose(persona: str, r: dict) -> str:
    """规则在前，人设在最后——最后说的那句最算数。"""
    head = slim(r)
    body = (persona or "").strip()
    if not body:
        return head
    return head + "\n\n你是谁：\n" + body


# ------------------------------------------------------------------ 自由模式
# 不给规矩，只给处境。人不是照着规则说话，人是带着状态说话。
MOOD = [
    ("joy", "心里是亮的"),
    ("contentment", "挺踏实"),
    ("sadness", "心里坠着"),
    ("melancholy", "闷闷的，也说不上为什么"),
    ("wronged", "有点委屈，还没散"),
    ("anger", "有火，压着"),
    ("irritability", "烦，一点就着"),
]

NEAR = [
    (0.70, "熟到不用客气了"),
    (0.45, "挺熟的，能开玩笑"),
    (0.25, "认识，还没到那份上"),
    (0.00, "不太熟"),
]


def mood(state: dict) -> str:
    """把数值翻成人话，不给她看小数点。"""
    if not state:
        return "平的，没什么起伏"
    top = sorted(((v, k) for k, v in state.items() if k in dict(MOOD)),
                 reverse=True)
    if not top or top[0][0] < 0.34:
        return "平的，没什么起伏"
    hits = [dict(MOOD)[k] for v, k in top[:2] if v >= 0.34]
    return "，".join(hits)


def near(state: dict) -> str:
    c = (state or {}).get("closeness", 0.0)
    for line, word in NEAR:
        if c >= line:
            return word
    return "不太熟"


WANT_SUB = {
    "质问": "他在要一个说法",
    "求确认": "他在问你怎么看他，等一句准话",
    "被嫌弃": "这句是冲你来的，不是在倒苦水",
}

WANT = {
    "接住": "他在倒苦水，没在问事",
    "方案": "他真在问事，等一个说法",
    "态度": "他在问你怎么看他，等一句准话",
    "闲聊": "他没什么事，就是来说一句",
}


def other(r: dict) -> str:
    """对方这一句是什么性质。说的是他在干什么，不是她该怎么答。

    「闲聊」是没匹配上任何词时的兜底，不是真判出来的。兜底的这一条不能往下给：
    给了她就当成「他没什么事」，对方真要问事也照着闲聊应付，反而更不沾边。
    判不出来就不说——不知道就不张嘴，这本身就是她该有的样子。
    """
    bits = []
    sub = r.get("subtype") or ""
    intent = r.get("intent")
    want = WANT_SUB.get(sub) or WANT.get(intent)
    if want == WANT.get("闲聊"):
        want = None
    if want:
        bits.append(want)
    cons = r.get("constraints") or {}
    if cons.get("volume") == "降":
        bits.append("他这几句都回得很短")
    if cons.get("hot"):
        bits.append("你自己还带着火")
    if r.get("teased"):
        bits.append("他这句在逗你，不见得是真嫌你")
    js = cons.get("jest_scale")
    if js is not None and js < 0.6:
        bits.append("玩笑的余地很小")
    return "；".join(bits)


def free(persona: str, r: dict, now: str = "") -> str:
    """只有处境和她自己，没有一个「不许」。"""
    life = r.get("life") or {}
    lines = []

    head = "现在" + (f"是{now}，" if now else "，")
    act = (life.get("activity") or "").strip()
    # 活动名有的自带「在」（在吃晚饭），有的不带（赶作业），拼的时候别叠字
    if act.startswith("在") or act.startswith("正"):
        lines.append(head + "你" + act + "。")
    elif act:
        lines.append(head + "你在" + act + "。")
    else:
        lines.append(head + "你闲着。")

    lines.append("心情：" + mood(r.get("state")) + "。")
    who_line = (r.get("person") or "").strip()
    if who_line:
        lines.append(who_line if who_line.startswith("跟他") else "跟他：" + who_line)
    else:
        lines.append("跟他：" + near(r.get("state")) + "。")
    lk = (r.get("likes") or "").strip()
    if lk:
        lines.append(lk)
    o = other(r)
    if o:
        lines.append("他这会儿：" + o + "。")
    ntc = (r.get("notice") or "").strip()
    if ntc:
        lines.append(ntc)
    cu = (r.get("curious") or "").strip()
    if cu:
        lines.append(cu)
    terms = (r.get("terms") or "").strip()
    if terms:
        lines.append(terms)
    topics = (r.get("topics") or "").strip()
    if topics:
        lines.append(topics)
    mth = (r.get("mouth") or "").strip()
    pl = (r.get("plain") or "").strip()
    if pl:
        lines.append(pl)
    sw = (r.get("swear") or "").strip()
    if sw:
        lines.append(sw)
    if mth:
        lines.append(mth)
    gd = (r.get("mouth_guard") or "").strip()
    if gd:
        lines.append(gd)

    body = (persona or "").strip()
    if body:
        lines.append("\n你是谁：\n" + body)
    return "\n".join(lines).strip()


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

    fake = {
        "reply_shape": "只接不解决",
        "tone": "语速略慢、黏人程度略黏",
        "behavior": "果断度略低、主动性略弱",
        "label": "日常",
        "life": {"mode": "闲"},
    }
    s = slim(fake)
    case("压完不超八十个字", len(s) <= 80)
    case("留了接法", "先接住" in s)
    case("留了语气", "语速略慢" in s)
    case("没留禁令堆", "不许" not in s and "不要给方案、不要讲道理" not in s)

    sl = slim({**fake, "life": {"mode": "睡"}})
    case("睡着会说短", "只说一句" in sl)

    full = compose("我是鱼，二十二，在郑州读大二，说话爱带个「啊」。", fake)
    case("人设在最后", full.rstrip().endswith("啊」。"))
    case("规则在前面", full.startswith("先接住"))
    case("总长不超两百", len(full) <= 200)

    case("没人设也不炸", compose("", fake) == s)

    fr = free("我是鱼，二十二。", {**fake, "state": {"sadness": 0.42, "closeness": 0.5},
                                   "intent": "接住"})
    case("处境里说了他在干什么", "倒苦水" in fr)
    case("不回他该怎么答", "应该" not in fr and "要回答" not in fr)
    step = free("我是鱼。", {**fake, "state": {"closeness": 0.5},
                             "constraints": {"jest_scale": 0.3}})
    case("余地小时说得出来", "玩笑的余地很小" in step)
    te = free("我是鱼。", {**fake, "state": {"closeness": 0.5}, "teased": "哈哈你好笨"})
    case("逗和骂分得开", "在逗你" in te)
    hurt = free("我是鱼。", {**fake, "state": {"closeness": 0.5},
                             "intent": "态度", "subtype": "被嫌弃"})
    case("被骂不说成求准话", "冲你来的" in hurt and "准话" not in hurt)
    case("自由模式没有一个「别」", "别" not in fr and "不许" not in fr and "不要" not in fr)
    case("自由模式也没「必须」", "必须" not in fr and "记得" not in fr)
    case("说了她在干什么", "赶作业" in fr or "闲着" in fr)
    dbl = free("我是鱼。", {**fake, "life": {"activity": "在吃晚饭"}})
    case("活动自带「在」时不叠字", "在在" not in dbl)
    case("心情翻成了人话", "心里坠着" in fr)
    case("熟人说得出来", "挺熟的" in fr)
    case("自由模式人设也在末尾", fr.rstrip().endswith("二十二。"))

    print(f"\n{ok}/{ok + fail} 通过")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    import sys
    sys.exit(_check())