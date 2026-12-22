"""跟上网速：抓一眼公开热搜，知道这两天大家在说什么。

只抓，不判断。抓到的话题存进 learn 的 topic 表，过几天自动凉。
哪个是梗、什么意思，由她自己读标题去猜——猜错了也比一片空白强。

两个源都是公开 JSON，不用 key：
  百度热搜   top.baidu.com
  B站热搜    api.bilibili.com
失败就返回空，绝不让抓取拖垮主链路。
"""

from __future__ import annotations

import json
import re
import time
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")

SRC = {
    "百度": "https://top.baidu.com/api/board?platform=wise&tab=realtime",
    "B站": "https://api.bilibili.com/x/web-interface/search/square?limit=15",
}


def _get(url: str, timeout: float = 6.0):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": "application/json,text/plain,*/*",
        "Referer": "https://www.baidu.com/",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", "ignore")
    return json.loads(raw)


def _walk(obj, key: str, depth: int = 0):
    """不管 JSON 套几层，把带某个键的字典全捞出来。接口改版也不怕。"""
    if depth > 8:
        return
    if isinstance(obj, dict):
        if key in obj:
            yield obj
        for v in obj.values():
            yield from _walk(v, key, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk(v, key, depth + 1)


# 她是个网友，不主动聊时政、灾祸、刑案。这类标题连存都不存，省得哪天嘴上没把门。
SKIP = re.compile(
    r"习近平|总书记|政治局|国务院|人大|政协|主席|总理|外长|外交部|国防部|"
    r"李家超|蔡英文|赖清德|台湾|台独|港独|疆独|藏独|"
    r"去世|逝世|身亡|遇难|死亡|自杀|轻生|坠亡|亡妻|离世|病逝|讣告|殡|"
    r"枪击|爆炸|恐袭|强奸|猥亵|"
    r"反腐|纪委|落马|被查|判刑|庭审")


def _clean(t: str) -> str:
    t = re.sub(r"\s+", " ", str(t or "")).strip()
    return t[:40]


def baidu(n: int = 12) -> list[dict]:
    try:
        data = _get(SRC["百度"])
    except Exception:                           # noqa: BLE001
        return []
    out, seen = [], set()
    for d in _walk(data, "word"):
        w = _clean(d.get("word"))
        if not w or w in seen or SKIP.search(w):
            continue
        seen.add(w)
        try:
            hot = float(d.get("hotScore") or 0)
        except (TypeError, ValueError):
            hot = 0.0
        out.append({"title": w, "desc": _clean(d.get("desc")), "hot": hot, "src": "百度"})
        if len(out) >= n:
            break
    return out


def bilibili(n: int = 12) -> list[dict]:
    try:
        data = _get(SRC["B站"])
    except Exception:                           # noqa: BLE001
        return []
    out, seen = [], set()
    for d in _walk(data, "keyword"):
        w = _clean(d.get("keyword"))
        if not w or w in seen or SKIP.search(w):
            continue
        seen.add(w)
        out.append({"title": w, "desc": _clean(d.get("show_name")), "hot": 0.0, "src": "B站"})
        if len(out) >= n:
            break
    return out


def fetch_all(n: int = 12) -> list[dict]:
    """两个源合起来，按标题去重。"""
    out, seen = [], set()
    for item in baidu(n) + bilibili(n):
        key = item["title"].lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def refresh(conn, n: int = 12, now: float | None = None) -> dict:
    """抓一轮，写进 topic 表。返回抓到几条、新的是几条。"""
    from . import learn
    items = fetch_all(n)
    if not items:
        return {"fetched": 0, "new": 0, "error": "抓不到，可能断网或接口改了"}
    new = 0
    for it in items:
        if learn.put_topic(conn, it["title"], it.get("desc", ""),
                           it.get("src", ""), it.get("hot", 0.0), now=now):
            new += 1
    return {"fetched": len(items), "new": new}


def _cli():
    import sys
    if len(sys.argv) > 1 and sys.argv[1] in ("refresh", "save"):
        from . import emotion
        from .bridge import DEFAULT_DB
        conn = emotion.connect(DEFAULT_DB)
        print(json.dumps(refresh(conn), ensure_ascii=False))
        return
    rows = fetch_all()
    for r in rows:
        print(f"[{r['src']}] {r['title']}  {r['desc'][:24]}")
    if not rows:
        print("拿不到，检查网络")


if __name__ == "__main__":
    _cli()
