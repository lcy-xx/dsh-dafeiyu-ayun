"""给 DSH 插件用的入口：读进来一条消息，吐出去她那会儿的处境。

宿主（Node 插件）只需要这一条通路，不关心里面有几层：

    {"text":"在吗","user":"主人","chat":"default","occasion":"闲聊"}
→
    {"ok":true,"scene":"现在…。心情：…。","state":{…}}

命令行试：

    echo '{"text":"在吗"}' | python3 -m core.dsh_scene

也可以直接丢一句话进去（不是 JSON 就当成纯文本）：

    echo '在吗' | python3 -m core.dsh_scene

注意：这个入口会写库（人物的好恶、话题、情绪都会变），跟真人聊过一样。
调试时想只看不写，传 "apply": false。
"""

from __future__ import annotations

import json
import sys
import time

from .bridge import Bridge
from .compose import free


def _lite(text: str) -> str:
    """只留真会改她说话的那几行。

    完整版把她这会儿的处境念了二百多字——心情、关系、好恶、白话档、忌口清单全在。
    可人开口前不会先读一份说明书；念得越全，她越像在照单执行。

    留的：几点、在干嘛、心情、跟他的关系、她心里怎么看他，以及他自己这一句是什么性质。

    最后这条是后补的。原来砍掉它，她手里只有自己的状态、没有对方的状态，
    于是只能照字面猜他在说什么，猜偏了就答非所问。这条说的是他在干嘛
    （倒苦水／问事／逗你），不是她该怎么答，所以留着不算说明书。
    """
    keep = []
    for line in text.split("\n"):
        s = line.strip()
        if not s:
            continue
        if (s.startswith("现在是") or s.startswith("心情：")
                or s.startswith("跟他：") or s.startswith("这人在她心里：")
                or s.startswith("他这会儿：")):
            keep.append(s)
    return "\n".join(keep)


def scene(text: str, user: str = "主人", chat: str = "default",
          occasion: str = "闲聊", relation: str = "auto",
          apply: bool = True, persona: str = "", level: str = "full") -> dict:
    """一句进来，处境出去。

    persona 默认留空：宿主（DSH）那边本来就有她的人设，这里只补处境，
    免得同一份人设讲两遍、把模型念岔。
    level=full 给完整处境；level=lite 只给四行，剩下的让模型自己长。
    """
    b = Bridge()
    try:
        r = b.turn(text, chat=chat, user=user, occasion=occasion,
                   relation=relation, apply=apply)
        now = time.strftime("%H:%M")
        body = free(persona, r, now)
        if str(level).lower() == "lite":
            body = _lite(body)
        return {
            "ok": True,
            "scene": body,
            "state": r.get("state") or {},
            "persona": b.persona,
            "level": str(level).lower(),
        }
    finally:
        b.close()


def main() -> int:
    raw = sys.stdin.read().strip()
    if not raw:
        print(json.dumps({"ok": False, "error": "没有输入"},
                         ensure_ascii=False))
        return 1

    try:
        req = json.loads(raw)
        if not isinstance(req, dict):
            req = {"text": str(req)}
    except Exception:
        req = {"text": raw}

    try:
        out = scene(
            str(req.get("text", "")),
            str(req.get("user", "主人")),
            str(req.get("chat", "default")),
            str(req.get("occasion", "闲聊")),
            str(req.get("relation", "auto")),
            bool(req.get("apply", True)),
            str(req.get("persona", "")),
            str(req.get("level", "full")),
        )
    except Exception as e:                                  # 绝不把异常抛给宿主
        out = {"ok": False, "error": f"{type(e).__name__}: {e}"}

    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
