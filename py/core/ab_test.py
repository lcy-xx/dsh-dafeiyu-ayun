"""模型对比：同一段提示，喂给几个模型，各出几条，人眼判。

用法：

    # 1. 把人设（DSH 里那段）原样存到 config/persona.txt
    # 2. 填好 key
    export YU_API_KEY=sk-xxx
    export YU_API_BASE=https://api.deepseek.com/v1
    export YU_AB_MODELS=deepseek-chat,deepseek-reasoner

    python3 -m core.ab_test "今天好累"
    python3 -m core.ab_test "今天好累" -n 3        # 每个模型出三条

提示里拼的是：人设 + 她那 261 字 + 你这句话，跟真实链路一致。
只换模型这一个变量，差别就是模型带来的。
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

from .bridge import Bridge
from .compose import slim

ROOT = Path(__file__).resolve().parent.parent
PERSONA_FILE = ROOT / "config" / "persona.txt"

API_BASE = os.environ.get("YU_API_BASE", "https://api.deepseek.com/v1").rstrip("/")
API_KEY = os.environ.get("YU_API_KEY", "")
MODELS = [m.strip() for m in os.environ.get(
    "YU_AB_MODELS", "deepseek-chat").split(",") if m.strip()]


def load_persona() -> str:
    if not PERSONA_FILE.exists():
        return ""
    return PERSONA_FILE.read_text(encoding="utf-8").strip()


def call(model: str, system: str, user: str, temperature: float = 0.85) -> str:
    body = {
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
        "temperature": temperature,
        "max_tokens": 200,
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
        return f"[{model} 报错 {e.code}]"
    except Exception as e:
        return f"[{model} 连不上：{e}]"


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("-")]
    n = 2
    for i, a in enumerate(argv):
        if a == "-n" and i + 1 < len(argv):
            n = int(argv[i + 1])
    if not args:
        print('用法：python3 -m core.ab_test "今天好累" [-n 3]')
        return 2
    text = args[0]

    persona = load_persona()
    if not persona:
        print(f"没找到人设：{PERSONA_FILE}")
        print("把你 DSH 里那段人设原样粘进这个文件，再跑一次。")
        print("（没有它对比没意义——模型比的是「带着人设谁说得像人」）\n")

    b = Bridge()
    # 对比模型能力时把生活线摘掉：凌晨测出来全是"睡着了回得很短"，比不出聪明
    r = b.turn(text, chat="私聊:主人", user="主人", no_life=True)
    head = slim(r)
    system = (head + "\n\n你是谁：\n" + persona).strip() if persona else head

    print(f"输入：{text}")
    print(f"提示：调节段 {len(head)} 字 + 人设 {len(persona)} 字（人设放末尾）")
    print(f"旧版这段是 {len(r['prompt'])} 字，压掉了 {len(r['prompt']) - len(head)} 字")
    print(f"档位 {r['abstract']}　温度 {r['temperature']}　接法 {r['reply_shape']}")
    print("=" * 60)

    if not API_KEY:
        print("没有 YU_API_KEY，只打印提示，不发请求。\n")
        print(system)
        return 0

    for m in MODELS:
        print(f"\n【{m}】")
        for i in range(n):
            print("  " + call(m, system, text).replace("\n", "\n  "))

    print("\n" + "=" * 60)
    print("看完自己判三件事：\n"
          "  1. 便宜的模型是不是更爱说漂亮话、更爱总结\n"
          "  2. 贵的模型是不是更敢短、敢怪、敢接一句没头没尾的\n"
          "  3. 换模型之后还是不像人，那就不是模型的事，是提示压得太死")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
