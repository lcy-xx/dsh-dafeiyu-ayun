"""多轮走向：记住最近几轮发生过什么，再决定这一句怎么接。

它不写库、不跨会话，只活在内存里。窗口默认五轮，话题一变就断开。
存的不是原文，是四样：谁在说、属于哪类、她上一轮出了什么形状、有没有认过错。

这一层解决的问题：
    "你怎么不回我消息" 第一次问，要的是一个态度；
    同一件事问到第三次，还按第一次答，就成了复读。

判定四种走向：
    首发        第一次提这件事
    被追问      同一件事第 2 次及以上，她还没认过错
    认错之后    她已经认过错，对方还在说
    话题已换    这一句不是上一件事了
"""

from __future__ import annotations

import re
from collections import deque

WINDOW = 5
TOPIC_OVERLAP = 0.34        # 二元组重叠率到这个数就算同一件事
APOLOGY_SHAPES = ("先认后说", "认了再改")  # 仅记录，不作认错判据
APOLOGY_WORDS = ("对不起", "我错了", "是我不好", "我道歉", "抱歉", "我的错")

# 明确把话题掰开的话。出现了就不往上一轮接
SWITCH_WORDS = ("算了", "不说了", "不提了", "换个话题", "说点别的", "对了",
                "话说回来", "先不说这个")
# 这类诉求换个说法还是同一件事，连续发基本就是在往下问
CHASE_INTENTS = ("态度",)


def _is_switch(text: str) -> bool:
    return any(w in (text or "") for w in SWITCH_WORDS)


def _continues(text: str, prev, intent: str) -> bool:
    """这一句是不是接着上一句在说。"""
    if _is_switch(text):
        return False
    if same_topic(text, prev.text):
        return True
    # 「你怎么不回我消息」→「你刚才到底去哪了」：字面不重合，但还在追同一件事
    if prev.intent == intent and intent in CHASE_INTENTS:
        return True
    return False


def _norm(text: str) -> str:
    return re.sub(r"[^\u4e00-\u9fa5a-z0-9]", "", (text or "").lower())


def _grams(text: str) -> set[str]:
    t = _norm(text)
    if len(t) <= 1:
        return {t} if t else set()
    return {t[i:i + 2] for i in range(len(t) - 1)}


def same_topic(a: str, b: str) -> bool:
    """两句是不是在说同一件事。中文没分词，用二元组重叠兜底。"""
    ga, gb = _grams(a), _grams(b)
    if not ga or not gb:
        return False
    short = min(len(ga), len(gb))
    return len(ga & gb) / short >= TOPIC_OVERLAP


def looks_apology(shape: str | None, text: str | None) -> bool:
    """这一轮算不算认过错。

    只看说出来的是什么，不看上一轮给的是什么形状。"先认后说"是她的语气方案，
    不是她已经道过歉——把方案当事实的话，同一件事问到第二次就会被判成
    "认错之后"，她会直接跳到给下一步，正面的问题就不答了。
    """
    t = text or ""
    return any(w in t for w in APOLOGY_WORDS)


class Turn:
    __slots__ = ("who", "text", "intent", "shape", "apologized")

    def __init__(self, who: str, text: str, intent: str,
                 shape: str | None = None, apologized: bool = False):
        self.who = who
        self.text = text
        self.intent = intent
        self.shape = shape
        self.apologized = apologized or looks_apology(shape, text)

    def as_dict(self) -> dict:
        return {"who": self.who, "text": self.text, "intent": self.intent,
                "shape": self.shape, "apologized": self.apologized}


class Thread:
    """一条对话线。默认五轮，超出自动丢最老的。

    一个实例可以同时持有好几条线，用 scope 分开——群聊 A 说的话不能算进
    群聊 B 的前文，否则她会在 B 里接着 A 的话往下答，或者把 A 的追问当成
    B 也在追问。宿主有多处对话入口时，一律传会话 id 当 scope：

        th = Thread()
        out = eq.analyze(text, thread=th, scope=chat_id, who=sender)

    不传 scope 时全部落在 "default" 线上，行为和以前一样。
    """

    DEFAULT_SCOPE = "default"

    def __init__(self, window: int = WINDOW, scope: str | None = None,
                 memory: int = 40):
        self.window = window
        self.scope = scope or self.DEFAULT_SCOPE
        self._lines: dict[str, deque[Turn]] = {}
        # 跨会话流水：只用来"记得他说过什么"，不参与判走向
        self.memory = memory
        self._stream: deque[tuple[str, Turn]] = deque(maxlen=memory)

    # ---------------------------------------------------------------- 线
    def _line(self, scope: str | None = None) -> deque[Turn]:
        key = scope or self.scope or self.DEFAULT_SCOPE
        line = self._lines.get(key)
        if line is None:
            line = deque(maxlen=self.window)
            self._lines[key] = line
        return line

    @property
    def turns(self) -> deque[Turn]:
        """当前 scope 上的那条线。"""
        return self._line()

    def use(self, scope: str | None) -> "Thread":
        """切到另一条线。返回自己，方便链式调用。"""
        self.scope = scope or self.DEFAULT_SCOPE
        self._line()
        return self

    def scopes(self) -> list[str]:
        return sorted(self._lines)

    def forget(self, scope: str | None = None) -> int:
        """丢掉某条线（默认当前这条），返回丢了几轮。"""
        key = scope or self.scope
        line = self._lines.pop(key, None)
        return len(line) if line else 0

    # ---------------------------------------------------------------- 写
    def push(self, who: str, text: str, intent: str,
             shape: str | None = None, apologized: bool = False,
             scope: str | None = None) -> Turn:
        t = Turn(who, text, intent, shape, apologized)
        self._line(scope).append(t)
        self._stream.append((scope or self.scope, t))
        return t

    def clear(self, scope: str | None = None) -> None:
        self._line(scope).clear()

    # ---------------------------------------------------------------- 读
    def last(self, who: str | None = None, scope: str | None = None) -> Turn | None:
        for t in reversed(self._line(scope)):
            if who is None or t.who == who:
                return t
        return None

    def streak(self, who: str | None = None, intent: str | None = None,
               scope: str | None = None) -> int:
        """这条线上，这个人的连续同类发言有几条（从尾部往前数）。"""
        n = 0
        for t in reversed(self._line(scope)):
            if who is not None and t.who != who:
                break
            if intent is not None and t.intent != intent:
                break
            n += 1
        return n

    def judge(self, text: str, who: str | None = None,
              intent: str | None = None, scope: str | None = None) -> dict:
        """这一句该按哪种走向接。只看，不写。只看这一条线上的。"""
        line = self._line(scope)
        prev = None
        for t in reversed(line):
            if who is None or t.who == who:
                prev = t
                break
        if prev is None:
            return {"turn": "首发", "repeat": 1, "last_shape": None,
                    "apologized": False, "since": None}

        intent = intent or prev.intent
        if not _continues(text, prev, intent):
            return {"turn": "话题已换", "repeat": 1, "last_shape": prev.shape,
                    "apologized": prev.apologized, "since": prev.text}

        # 她刚认过错——不一定是上一条，但一定在线上
        tail = line[-1] if line else None
        if tail is not None and tail is not prev and tail.apologized:
            return {"turn": "认错之后", "repeat": 2, "last_shape": tail.shape,
                    "apologized": True, "since": prev.text}
        if prev.apologized:
            return {"turn": "认错之后", "repeat": 2, "last_shape": prev.shape,
                    "apologized": True, "since": prev.text}

        repeat = self.streak(who, intent, scope) + 1
        if repeat >= 2:
            return {"turn": "被追问", "repeat": repeat, "last_shape": prev.shape,
                    "apologized": False, "since": prev.text}

        return {"turn": "首发", "repeat": 1, "last_shape": prev.shape,
                "apologized": False, "since": prev.text}

    def snapshot(self, scope: str | None = None) -> list[dict]:
        return [t.as_dict() for t in self._line(scope)]

    # ---------------------------------------------------------------- 跨会话的记得
    def recall(self, scope: str | None = None, who: str | None = None,
               limit: int = 2) -> list[dict]:
        """别处说过什么。只取别的会话线里的，当前这条不算。

        同一个人的优先；给了 who 就只取这个人的。文本超过 40 字的截断，
        记的是"他说了什么"，不是把整段话搬过来。
        """
        key = scope or self.scope
        same, other = [], []
        seen = set()
        for sc, t in reversed(self._stream):
            if sc == key:
                continue
            if not t.text or t.text in seen:
                continue
            if who is not None and t.who != who:
                continue
            seen.add(t.text)
            item = {"scope": sc, "who": t.who, "text": t.text.strip(),
                    "intent": t.intent}
            (same if who is None else same).append(item)
            if len(item["text"]) > 40:
                item["text"] = item["text"][:40]
            if len(same) >= limit:
                break
        return (same or other)[:limit]

    def brief(self, scope: str | None = None, who: str | None = None,
              limit: int = 2) -> str:
        """一句可以直接拼进提示的"他之前在别处说过"。

        只说记得到什么，并且明确两句边界：别当这一轮的追问，别装没听过。
        不返回会话 id，也不带那边的语气。
        """
        # 只在"刚切过来"的第一句提一次。这条线自己已经说过话，就不再提别处的事，
        # 否则每句都要先背一遍群里的旧话，反而像串台。
        if len(self._line(scope)) >= 1:
            return ""
        items = self.recall(scope, who, limit)
        if not items:
            return ""
        said = "；".join(f"「{i['text']}」" for i in reversed(items))
        return (f"（他之前在别处说过{said}。这一轮按这一轮判，别把那边的追问当这边的追问；"
                f"但别装着没听过，该接着的接着。）")


# ---------------------------------------------------------------- 与情商的接法

TURN_HOW = {
    "被追问": ("（同一件事问到第 {n} 次，她上一轮还没认过错。不要重复上一轮说过的话，"
               "直接给一个具体的答案，一句话说完，不要再反问。）"),
    "认错之后": ("（她上一轮已经认过错，对方还在说。不要再道歉第二次，"
                 "给一个能被验证的下一步，说完就停，不解释动机。）"),
    "话题已换": "（话题已经换了。按这一句重新判，不要把上一轮的火带到这一轮。）",
}


def attach(result: dict, ctx: dict) -> dict:
    """把走向结论并进一次 eq 判断的结果里，返回同一个 dict。"""
    result = dict(result)
    result["turn_state"] = ctx["turn"]
    result["turn_repeat"] = ctx["repeat"]

    how = TURN_HOW.get(ctx["turn"])
    if how:
        if "{n}" in how:
            how = how.format(n=ctx["repeat"])
        base = result.get("prompt") or ""
        result["prompt"] = (base + how) if base else how
        result["turn_how"] = how

    # 被追问和认错之后都不再追问，把球交回去
    if ctx["turn"] in ("被追问", "认错之后"):
        result["max_followup"] = 0
    return result


# ---------------------------------------------------------------- CLI

DEMO = [
    ("同一件事问到第三次", [
        ("主人", "你怎么不回我消息", "态度"),
        ("主人", "你刚才到底去哪了", "态度"),
        ("主人", "你说话啊", "态度"),
    ]),
    ("认过错之后还在说", [
        ("主人", "你怎么不回我消息", "态度"),
        ("鱼", "对不起，是我不好", "态度", "先认后说"),
        ("主人", "那你刚才到底干嘛去了", "态度"),
    ]),
    ("话题已经换了", [
        ("主人", "你怎么不回我消息", "态度"),
        ("主人", "算了，今天天气不错", "闲聊"),
    ]),
    ("新人插进来", [
        ("主人", "你怎么不回我消息", "态度"),
        ("路人", "在吗", "闲聊"),
    ]),
]


def cmd_demo() -> None:
    print("多轮走向演示（窗口 {} 轮）".format(WINDOW))
    for title, script in DEMO:
        print(f"\n── {title}")
        th = Thread()
        for row in script:
            who, text, intent = row[0], row[1], row[2]
            shape = row[3] if len(row) > 3 else None
            ctx = th.judge(text, who, intent)
            print(f"   {who:2s} 「{text}」 → {ctx['turn']}"
                  f"（第 {ctx['repeat']} 次）")
            th.push(who, text, intent, shape)
        print(f"   线里 {len(th.turns)} 轮")


def cmd_check() -> None:
    cases = [
        (["你怎么不回我消息", "你刚才到底去哪了", "你说话啊"], "被追问"),
        (["你怎么不回我消息", "对不起是我不好", "那你刚才到底干嘛去了"], "认错之后"),
        (["你怎么不回我消息", "今天天气不错"], "话题已换"),
        (["你怎么不回我消息", "在吗"], "话题已换"),
    ]
    ok = 0
    for lines, want in cases:
        th = Thread()
        got = None
        for i, line in enumerate(lines):
            from .eq import classify
            who = "鱼" if "对不起" in line else "主人"
            intent = classify(line)["intent"]
            ctx = th.judge(line, who, intent)
            got = ctx["turn"]
            th.push(who, line, intent, "先认后说" if "对不起" in line else None)
        flag = "✓" if got == want else "✗"
        print(f"{flag} {want:6s} ← {got:6s}  {lines}")
        ok += got == want

    # 形状不是认错：态度类默认形状就是「先认后说」，不能因此判成认错之后
    th0 = Thread()
    seq = ["你怎么不回我消息", "你刚才到底去哪了"]
    got0 = None
    for line in seq:
        got0 = th0.judge(line, "主人", "态度")["turn"]
        th0.push("主人", line, "态度", "先认后说")
    flag = "✓" if got0 == "被追问" else "✗"
    print(f"{flag} 形状不当认错  ← 第二句判为「{got0}」（应为被追问）")
    ok += got0 == "被追问"

    # 隔离：A 群里连问三句，不能在 B 群里被当成追问
    th = Thread()
    for line in ["你怎么不回我消息", "你刚才到底去哪了", "你说话啊"]:
        th.judge(line, "主人", "态度", scope="group_A")
        th.push("主人", line, "态度", scope="group_A")
    cross = th.judge("你怎么不回我消息", "主人", "态度", scope="group_B")["turn"]
    flag = "✓" if cross == "首发" else "✗"
    print(f"{flag} 跨会话隔离  ← B 群里判为「{cross}」（应为首发）")
    ok += cross == "首发"

    # 隔离：两条线各存各的，轮数互不加
    th2 = Thread()
    th2.push("主人", "你怎么不回我消息", "态度", scope="A")
    th2.push("主人", "在吗", "态度", scope="B")
    sizes = (len(th2.snapshot("A")), len(th2.snapshot("B")))
    flag = "✓" if sizes == (1, 1) else "✗"
    print(f"{flag} 分线计数    ← A={sizes[0]} B={sizes[1]}（应各 1）")
    ok += sizes == (1, 1)

    # 跨会话记得：群里说过的事，私聊要能想起来；但不影响私聊的走向判定
    th3 = Thread()
    th3.push("主人", "你刚才到底去哪了", "态度", None, scope="群A")
    th3.push("主人", "算了，不说了", "态度", None, scope="群A")
    mem = th3.recall(scope="私聊", who="主人")
    later = th3.judge("在吗", "主人", "闲聊", scope="私聊")["turn"]
    flag = "✓" if len(mem) == 2 and later == "首发" else "✗"
    print(f"{flag} 记得但不串  ← 私聊想起{len(mem)}条，判为「{later}」")
    ok += len(mem) == 2 and later == "首发"

    th4 = Thread()
    th4.push("主人", "你怎么不回我消息", "态度", None, scope="群A")
    th4.push("主人", "在吗", "闲聊", None, scope="私聊")
    th4.push("主人", "今天吃什么", "闲聊", None, scope="私聊")
    stale = th4.brief(scope="私聊", who="主人")
    flag = "✓" if stale == "" else "✗"
    print(f"{flag} 聊开就不提  ← 私聊两轮后 brief {'仍提' if stale else '为空'}")
    ok += stale == ""

    own = th3.recall(scope="群A")
    flag = "✓" if not own else "✗"
    print(f"{flag} 别处才叫记得  ← 群里自查拿到 {len(own)} 条（应 0）")
    ok += not own

    print(f"\n{ok}/{len(cases) + 6}")


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "demo"
    if cmd == "check":
        cmd_check()
    elif cmd == "demo":
        cmd_demo()
    else:
        cmd_demo()
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv))
