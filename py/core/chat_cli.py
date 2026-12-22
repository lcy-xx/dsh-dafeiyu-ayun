"""命令行对话：把六层接上云端模型，坐在终端里跟她说话。

她这一套只出提示，不出句子。所以要有个宿主把两头接起来：
    你说一句 → Bridge.turn 算出该怎么接 → 交给模型 → 模型回一句 → 发出去

用法：

    export YU_API_KEY=sk-xxx
    export YU_API_BASE=https://api.deepseek.com/v1     # 任何 OpenAI 兼容接口
    export YU_MODEL=deepseek-chat
    python3 -m core.chat_cli

没填 key 也能跑，只是她不会说话——这时候按 /提示 能看到每一轮拼出来的那段提示，
先看清楚她"心里"是什么状态，再去配 key。
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

import time
from pathlib import Path

from .bridge import Bridge
from .compose import free

PERSONA_FILE = Path(__file__).resolve().parent.parent / "config" / "persona.txt"

API_BASE = os.environ.get("YU_API_BASE", "https://api.deepseek.com/v1").rstrip("/")
API_KEY = os.environ.get("YU_API_KEY", "")
MODEL = os.environ.get("YU_MODEL", "deepseek-chat")

MAX_TURNS = 12          # 带多少轮历史，多了费钱也没用


def _temp(t: float) -> float:
    """她给的是 −1 到 1 的冷暖，模型要的是 0 到 1.5 的散度。"""
    return round(0.72 + 0.42 * float(t or 0), 2)


def llm(system: str, msgs: list, temperature: float = 0.9) -> str:
    if not API_KEY:
        return ""
    body = {
        "model": MODEL,
        "messages": [{"role": "system", "content": system}] + msgs,
        "temperature": max(0.1, min(1.5, temperature)),
        "max_tokens": 400,
    }
    req = urllib.request.Request(
        API_BASE + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + API_KEY})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.loads(r.read().decode())
        return data["choices"][0]["message"]["content"].strip()
    except urllib.error.HTTPError as e:
        return f"（接口报错 {e.code}：{e.read()[:200].decode(errors='replace')}）"
    except Exception as e:
        return f"（连不上：{e}）"


def main() -> int:
    b = Bridge()
    hist: list = []
    print("跟她说话，/help 看命令，空行退出。\n")

    while True:
        try:
            text = input("你：").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not text:
            break

        if text.startswith("/"):
            cmd = text[1:].strip()
            if cmd in ("help", "h", "?"):
                print("  /状态   她现在什么心情、有没有劲\n"
                      "  /念头   她的念头账本\n"
                      "  /想     让她起一次念（太频会拒）\n"
                      "  /主动   问她这会儿会不会先开口\n"
                      "  /提示   上一轮拼给模型的完整提示\n"
                      "  /清空   清掉对话历史\n")
            elif cmd == "状态":
                m = b.mood()
                print(f"  精力 {m['energy']:.2f}　想念 {m['miss']:.2f}　"
                      f"想说话 {m['urge']:.2f}　{m['label']}")
            elif cmd == "念头":
                rows = b.thoughts(8)
                if not rows:
                    print("  还没攒下什么")
                for r in rows:
                    print(f"  [{r['kind']}] {r['text']} · {r['state']}")
            elif cmd == "想":
                r = b.think()
                print("  " + (r["prompt"].replace("\n", "\n  ") if r else "这会儿不想想事"))
            elif cmd == "主动":
                r = b.idle(chat="私聊:主人", take=False)
                print(f"  {r.get('should')}　{r.get('why') or r.get('kind')}")
            elif cmd == "提示":
                print("  " + LAST.get("prompt", "（还没有）").replace("\n", "\n  "))
            elif cmd == "清空":
                hist.clear()
                print("  清了")
            else:
                print("  没有这个命令")
            continue

        r = b.turn(text, chat="私聊:主人", user="主人")
        persona = PERSONA_FILE.read_text(encoding="utf-8").strip() if PERSONA_FILE.exists() else ""
        prompt = free(persona, r, now=time.strftime("%H:%M"))
        LAST["prompt"] = prompt

        hist.append({"role": "user", "content": text})
        hist = hist[-MAX_TURNS * 2:]
        reply = llm(prompt, hist, _temp(r.get("temperature")))

        lf = r.get("life") or {}
        if lf.get("mode") == "睡":
            print(f"  （{lf['activity']}，被吵醒）")
        elif lf.get("mode") == "忙":
            print(f"  （{lf['activity']}，抽空回）")

        if not reply:
            print("鱼：（没接模型，先 export YU_API_KEY）\n")
            hist.pop()
            continue

        print("鱼：" + reply + "\n")
        hist.append({"role": "assistant", "content": reply})
        b.said("私聊:主人", reply)

    return 0


LAST: dict = {}

if __name__ == "__main__":
    sys.exit(main())
