"""接入网关：一条消息进来，一次走完四层，一段提示出去。

这一层不判任何事，只负责按顺序把几个模块串起来，并把"用哪个会话、跟谁说话、
什么场合"这些平台侧的信息翻译成模块认识的参数。换平台只改调用它的那几行，
下面的模块一行不动。

    from core.bridge import Bridge

    b = Bridge(persona="yu")              # 默认用 db/emotion.db
    r = b.turn("你怎么不回我消息", chat="群:发小", user="主人")
    r["prompt"]                          # 直接塞进系统提示
    r["temperature"]                     # 语音温度，接 TTS
    r["debug"]                           # 走向、形状、抽象度，排查用

不需要落库时用 Bridge(memory_only=True)，状态全在内存，进程退出即清空。
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from . import (emotion, modulate, eq, style, turns, proactive as pro,
               selfstate, tools_local, think as think_mod, life, people, learn, notice, mouth, rough, likes)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "db" / "emotion.db"

with open(ROOT / "config" / "emotion.json", "r", encoding="utf-8") as f:
    CFG = json.load(f)


def blank_state() -> dict:
    base = float(CFG.get("baseline", 0.30))
    return {k: base for k in CFG["channels"]}


class Bridge:
    """平台侧只需要一个实例和一个 turn()。

    参数：
        persona      人设，默认取配置里的 default
        db_path      情绪库路径；memory_only=True 时忽略
        memory_only  不落库，状态只在内存里活
        window       走向窗口轮数
        memory       是否把"他之前在别处说过什么"拼进提示
    """

    def __init__(self, persona: str | None = None, db_path: str | Path | None = None,
                 memory_only: bool = False, window: int = 5, memory: bool = True):
        self.persona = persona or CFG.get("persona", {}).get("default", "yu")
        self.memory_only = memory_only
        self.memory = memory
        self.conn = None
        self._lock = threading.Lock()   # 一条连接，一个锁，请求串行
        if not memory_only:
            self.conn = emotion.connect(Path(db_path) if db_path else DEFAULT_DB,
                                        check_same_thread=False)
        self.thread = turns.Thread(window=window)
        # 主动性：内存模式下用一个临时库，行为和落库一致
        if self.conn is not None:
            self.inner = selfstate.Inner(self.conn, self.persona)
            self.pro = pro.Proactive(self.conn, self.persona, inner=self.inner)
            self.hands = tools_local.Hands(self.conn)
        else:
            import sqlite3
            self._memconn = sqlite3.connect(":memory:", check_same_thread=False)
            self.hands = tools_local.Hands(self._memconn)
            self.inner = selfstate.Inner(self._memconn, self.persona)
            self.pro = pro.Proactive(self._memconn, self.persona, inner=self.inner)
        self._state = blank_state()
        self._touched = time.time()   # 内存模式按真实流逝时间衰减，和落库模式一致

    # ---------------------------------------------------------------- 状态
    def _apply_gate(self, deltas: dict, g: float):
        """把情绪增量按好恶倍数补差。已经写进去了，这里只补差额。"""
        cur = emotion.get_state(self.conn, self.persona)
        after = {}
        for c in cur:
            v = cur[c] + (deltas.get(c, 0.0) * (g - 1.0))
            after[c] = max(0.01, min(0.90, v))
        emotion._write_state(self.conn, after, "likes_gate", "好恶", self.persona)

    def state(self, audience: str | None = None) -> dict:
        if self.conn is not None:
            return emotion.get_state(self.conn, self.persona, audience=audience)
        # 内存模式：先按流逝时间衰减，再返回
        minutes = max(0.0, (time.time() - self._touched) / 60.0)
        if minutes > 0:
            self._state = emotion._decayed(self._state, minutes)
            self._touched = time.time()
        if audience is None:
            return dict(self._state)
        # 内存模式下不做 spillover 折算，直接把当前状态当表现态
        return dict(self._state)

    # ---------------------------------------------------------------- 主链路
    def turn(self, text: str, chat: str = "default", user: str = "主人",
             occasion: str = "闲聊", relation: str = "auto",
             can: bool = True, apply: bool = True,
             no_life: bool = False) -> dict:
        """一句进来，四层走完。

        chat     会话标识（群 id / 私聊对象 id），走向和记忆按它隔离
        user     谁在说话
        occasion 场合，正经 / 闲聊
        relation 关系，owner / acquainted / stranger / auto
                 auto 表示让她自己从人物档案里认，不用宿主传
        apply    是否把这句话记进情绪（一般都要，调试时可关）
        """
        with self._lock:
            return self._turn(text, chat, user, occasion, relation, can, apply,
                              no_life)

    def _turn(self, text, chat, user, occasion, relation, can, apply,
              no_life=False) -> dict:
        # 负一、人物：这是谁、跟他什么关系、他说过什么
        person_line = ""
        if self.conn is not None:
            try:
                if apply:
                    people.touch(self.conn, user, user)
                if relation == "auto":
                    relation = people.relation(self.conn, user)
                if apply:
                    people.say(self.conn, user, text)
                person_line = people.attitude(self.conn, user)
            except Exception:                   # noqa: BLE001
                person_line = ""
        elif relation == "auto":
            relation = "owner" if str(user) in people.owners() else "stranger"

        # 负零点五、学梗：他嘴里冒出来的黑话，先记一笔；她现在嘴边有哪些词
        learn_line = topic_line = curious_line = ""
        if self.conn is not None and apply:
            try:
                learn.hear(self.conn, text)
                learn_line = learn.line(self.conn)
                topic_line = learn.line_topics(self.conn, n=2)
                curious_line = learn.ask_line(self.conn, occasion=occasion)
            except Exception:                   # noqa: BLE001
                learn_line = topic_line = curious_line = ""

        # 负零点三、听话：这句和平时比，短了多少、隔了多久、用词变了没有
        notice_line = ""
        if self.conn is not None and apply:
            try:
                notice_line = notice.observe(self.conn, user, text)
            except Exception:                   # noqa: BLE001
                notice_line = ""

        # 零、主动性：他说了话，未回计数清零；顺手从这句里孵由头
        if self.pro is not None:
            self.pro.note_user(chat)
            self.inner.touched(chat)
            if apply and occasion != "正经" and relation != "stranger":
                self.pro.feed_text(chat, text)

        # 一、情绪：先按这句话更新，再读表现态
        # 正经场合和生人的话不改她的心情——外人说一句不该动她的情绪账
        if apply and occasion != "正经" and relation != "stranger":
            if self.conn is not None:
                ev0 = emotion.apply_event(self.conn, source_id=user, text=text,
                                          persona=self.persona)
                # 同样一句话，从喜欢的人嘴里和从烦的人嘴里出来，轻重不一样
                try:
                    trig0 = (ev0 or {}).get("trigger") or ""
                    if trig0 and trig0 != "light_chat":
                        # 先按旧账定这一句的轻重，再记账——不然这句话本身
                        # 会先把自己的账改掉，等于自己给自己定尺子
                        g = likes.gate(self.conn, user, trig0, pid=self.persona)
                        if abs(g - 1.0) >= 0.05 and (ev0 or {}).get("deltas"):
                            self._apply_gate(ev0["deltas"], g)
                        likes.bump(self.conn, user, trig0, text=text,
                                   pid=self.persona)
                except Exception:               # noqa: BLE001
                    pass
            else:
                trig, _, negated = emotion.match_trigger(text)
                if trig:
                    deltas = emotion.prepare_deltas(trig, self._state, negated=negated)
                    for k, v in deltas.items():
                        self._state[k] = max(0.01, min(0.90, self._state.get(k, 0.30) + v))
                    self._touched = time.time()
        state = self.state(audience=user)

        # 二、语气温度与行为偏移
        tone = modulate.render(state, occasion)

        # 三、接法：判定走向 + 情商形状
        e = eq.analyze(text, state, thread=self.thread, who=user,
                       occasion=occasion, relation=relation, can=can,
                       scope=chat, memory=self.memory)

        # 四、说法能多松
        f = style.render(state, occasion, relation)

        # 他在逗她、挤兑她的时候，给她阴阳那一类的词更合适
        if learn_line and (e.get("teased") or e.get("subtype") in ("调侃", "被嫌弃")):
            if self.conn is not None:
                learn_line = learn.line(self.conn, tag="阴阳") or learn_line

        # 四点三五、好恶：心里给这个人记的那笔账，攒的是月，不是分钟
        likes_line = ""
        if self.conn is not None and apply:
            try:
                likes_line = likes.line(self.conn, user, pid=self.persona)
            except Exception:                   # noqa: BLE001
                likes_line = ""

        # 四点四、白话：话松到什么程度。这是底子不是调料，正经场合给空
        plain_line, swear_line = "", ""
        if self.conn is not None and apply:
            try:
                plain_line = rough.tone(self.conn, state=state,
                                        serious=(occasion == "正经"),
                                        pid=user, relation=relation)
                swear_line = rough.blow_line(self.conn, state=state, pid=user,
                                            serious=(occasion == "正经"))
            except Exception:                   # noqa: BLE001
                plain_line, swear_line = "", ""

        # 四点五、嘴形：这会儿的人说话什么毛病，按松紧给，不是每轮都给
        mouth_line, mouth_guard = "", ""
        if self.conn is not None and apply and occasion != "正经":
            try:
                mouth_line = mouth.line(self.conn, level=f.get("level", 0.5), pid=user)
                mouth_guard = mouth.guard()
            except Exception:                   # noqa: BLE001
                mouth_line, mouth_guard = "", ""

        # 记进线里，下一轮才判得出第几次
        self.thread.push(user, text, e["intent"] or "闲聊",
                         e.get("reply_shape"), scope=chat)

        # 四点半、她在哪：她有自己的时间，不是随时待命
        lf = life.now_activity(self.conn or self._memconn, self.persona)
        if occasion != "正经" and not no_life:
            seg = [life.phase_text(lf), life.reply_hint(lf)]
            share = life.share_text(state, relation)
            if share:
                seg.append(share)
            live = "".join(seg)
        else:
            live = ""

        parts = [tone["prompt"], live, e["prompt"]]
        if f["prompt"]:
            parts.append(f["prompt"])

        return {
            "prompt": "".join(parts),
            "temperature": tone["temperature"],
            "temperature_label": modulate.temperature_label(tone["temperature"]),
            "tone": tone["tone"],
            "behavior": tone["behavior"],
            "intent": e["intent"],
            "subtype": e.get("subtype"),
            "reply_shape": e.get("reply_shape"),
            "teased": e.get("teased"),
            "constraints": e.get("constraints"),
            "turn": e.get("turn_state"),
            "abstract": f["level"],
            "label": f["label"],
            "tease": f["tease"],
            "person": person_line,
            "notice": notice_line,
            "curious": curious_line,
            "likes": likes_line,
            "plain": plain_line,
            "swear": swear_line,
            "mouth": mouth_line,
            "mouth_guard": mouth_guard,
            "terms": learn_line,
            "topics": topic_line,
            "state": state,
            "life": {"activity": lf["activity"], "mode": lf["mode"],
                     "hold": lf["hold"]},
            "debug": {
                "occasion": occasion,
                "relation": relation,
                "chat": chat,
                "user": user,
                "silent_style": f["silent"],
            },
        }

    # ---------------------------------------------------------------- 主动性
    def idle(self, chat: str = "default", user: str = "主人", relation: str = "owner",
             occasion: str = "闲聊", group: bool = False, take: bool = True) -> dict:
        """宿主定时唤醒：现在该不该先开口，以及因为什么开口。

        返回里没有一句话，只有一个由头。说什么由模型当场定。
        take=True 表示这次建议被采用了，顺手记账（日上限、冷却、未回计数）。
        """
        if self.pro is None:
            return {"should": False, "why": "没有连接"}
        if occasion == "正经":
            return {"should": False, "why": "正经场合不主动"}
        with self._lock:
            # 到点的念头先兑成由头：她是带着自己的事来的，不是空手找话
            if not group and not chat.startswith("群"):
                for th in think_mod.due(getattr(self, "conn", None) or self._memconn,
                                        self.persona):
                    think_mod.to_cue(getattr(self, "conn", None) or self._memconn,
                                     self.persona, th["id"], chat)
            r = self.pro.idle(chat, relation, self.state(audience=user),
                              group=group or chat.startswith("群"))
            if r.get("should") and take:
                self.pro.log(chat, r.get("kind") or "沉默", r.get("move"),
                             r.get("cue_id"), played=bool(r.get("played")))
            return r

    def recall(self, chat: str, topic: str, relation: str = "owner") -> dict:
        """群里有人聊到某件事，问她记不记得。只返回一句该不该接，不返回话。"""
        if self.pro is None:
            return {"should": False}
        with self._lock:
            r = self.pro.recall(chat, topic, relation)
            return {"should": bool(r), **(r or {})}

    def think(self, chat: str = "default", user: str = "主人") -> dict | None:
        """闲下来就该想事了。返回一段提示，交给模型写一句她自己的念头。"""
        conn = getattr(self, "conn", None) or self._memconn
        with self._lock:
            st = self.state(audience=user)
            if not think_mod.need(conn, self.persona, st):
                return None
            return think_mod.think(conn, self.persona, st)

    def remember(self, text: str, kind: str = "惦记", subject: str = "") -> int:
        """把模型写回来的那句念头存下。"""
        conn = getattr(self, "conn", None) or self._memconn
        with self._lock:
            return think_mod.remember(conn, self.persona, subject or text[:6], text, kind)

    def thoughts(self, limit: int = 10) -> list:
        """她的念头账本：她一天都在想什么。"""
        conn = getattr(self, "conn", None) or self._memconn
        with self._lock:
            return think_mod.ledger(conn, self.persona, limit)

    def mood(self, chat: str = "default", user: str = "主人") -> dict:
        """她此刻的状态：有没有劲、想不想说话。界面可以挂在状态栏上。"""
        with self._lock:
            return self.inner.tick(chat, self.state(audience=user))

    def said(self, chat: str, result: str | None = None) -> int:
        """她真发出去了、或者他说了结果，把对应由头闭环，别再提。"""
        if self.pro is None:
            return 0
        with self._lock:
            if result:
                return self.pro.close(chat, subject=result)
            return 0

    # ---------------------------------------------------------------- 收尾
    def decay(self) -> dict:
        """手动推一次衰减。定时任务里调，或者每轮开始前调。"""
        if self.conn is not None:
            return emotion.decay_now(self.conn, self.persona)
        return {}

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None


# ---------------------------------------------------------------- 自测

def _demo() -> None:
    b = Bridge(memory_only=True)
    scenes = [
        ("群:发小", "主人", "你怎么不回我消息", "闲聊", "owner"),
        ("群:发小", "主人", "你刚才到底去哪了", "闲聊", "owner"),
        ("私聊", "主人", "在吗", "闲聊", "owner"),
        ("私聊", "主人", "蛋糕是不是又忘了", "闲聊", "owner"),
        ("工作", "老板", "把这个方案改一下", "正经", "stranger"),
    ]
    for chat, who, text, occ, rel in scenes:
        r = b.turn(text, chat=chat, user=who, occasion=occ, relation=rel)
        print(f"[{chat}] {who}: {text}")
        print(f"   走向 {r['turn']} | 形状 {r['reply_shape']} | 温度 {r['temperature']:+.2f}"
              f" | 抽象 {r['abstract']} {r['label']}")
        print(f"   提示 {r['prompt'][:60]}…（共 {len(r['prompt'])} 字）")
    print(f"\n各线 {[(k, len(b.thread.snapshot(k))) for k in b.thread.scopes()]}")


def _check() -> None:
    b = Bridge(memory_only=True)
    ok = 0
    total = 0

    def case(name, cond):
        nonlocal ok, total
        total += 1
        ok += bool(cond)
        print(("✓ " if cond else "✗ ") + name)

    r1 = b.turn("你怎么不回我消息", chat="A", user="主人")
    case("首句判首发", r1["turn"] == "首发")
    r2 = b.turn("你刚才到底去哪了", chat="A", user="主人")
    case("同会话第二句判追问", r2["turn"] == "被追问")
    r3 = b.turn("在吗", chat="B", user="主人")
    case("换会话回到首发", r3["turn"] == "首发")
    case("换会话带得上别处的话", "之前在别处" in r3["prompt"])
    r4 = b.turn("今天吃什么", chat="B", user="主人")
    case("聊开之后不再提别处", "之前在别处" not in r4["prompt"])
    r5 = b.turn("把这个方案改一下", chat="C", user="老板", occasion="正经", relation="stranger")
    case("正经场合不注入风格", r5["abstract"] == 0.0)
    case("正经场合仍有语气和接法", r5["prompt"] != "")
    r6 = b.turn("在吗", chat="D", user="陌生人", relation="stranger")
    case("生人抽象封顶 0.20", r6["abstract"] <= 0.20)
    case("提示里有温度", isinstance(r6["temperature"], float))

    # 主动性：由头只给由头，不给句子
    import time as _t
    b2 = Bridge(memory_only=True)
    b2.turn("明天下午答辩，有点慌", chat="私聊:主人", user="主人")

    def wants(bb, chat, miss=0.92, energy=0.78):
        """把她推到「等着他来」的状态，模拟一整天没消息。"""
        bb.inner.conn.execute(
            "insert or replace into inner_state(persona, scope, energy, miss, at, turns) "
            "values (?,?,?,?,?,0)", (bb.persona, chat, energy, miss, _t.time()))
        bb.inner.conn.commit()

    wants(b2, "私聊:主人")
    case("说出来就孵由头", b2.pro.idle("私聊:主人", "owner", None)["should"] is True)
    i1 = b2.idle("私聊:主人", user="主人")
    case("主动开口有由头", i1.get("kind") == "追问结果")
    case("主动提示只给由头不给台词",
         "由头：" in i1.get("prompt", "") and "不要问" in i1.get("prompt", ""))
    i2 = b2.idle("私聊:主人", user="主人")
    case("连着两次不重复给", i2.get("should") is False or i2.get("cue_id") != i1.get("cue_id"))
    case("群里不主动找话", b2.idle("群:发小", group=True).get("should") is False)
    print(f"\n{ok}/{total}")


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "demo"
    if cmd == "demo":
        _demo()
    elif cmd == "check":
        _check()
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(__import__("sys").argv))
