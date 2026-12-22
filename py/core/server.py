"""本地服务：把 Bridge 包成一个 HTTP 接口，平台只要能发请求就能接。

只用标准库，不装任何东西。

    python3 -m core.server              # 默认 127.0.0.1:8788
    python3 -m core.server 0.0.0.0 8788 # 让同一台机器上的容器也能连

接口两个：

    POST /turn     一句话进来
    POST /idle     定时问：现在要不要先开口（只给由头）
    POST /recall   群里话题撞上了，要不要接一句
    POST /decay    手动推一次衰减
      {"text": "你怎么不回我消息", "chat": "群:发小", "user": "主人",
       "occasion": "闲聊", "relation": "owner"}
      → {"prompt": "...", "temperature": 0.13, "turn": "被追问", ...}

    GET /health → {"ok": true, "persona": "yu", "channels": 8}

接法：平台把用户这句话发过来，拿到 prompt 拼进系统提示，再让模型开口。
temperature 直接喂给 TTS 做冷暖，不用可忽略。
"""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .bridge import Bridge

HOST, PORT = "127.0.0.1", 8788
ROOT = "127.0.0.1"


class Handler(BaseHTTPRequestHandler):
    bridge: Bridge | None = None
    server_version = "dafeiyu-bridge/1.0"

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path.split("?")[0] in ("/health", "/"):
            self._send(200, {"ok": True, "persona": self.bridge.persona,
                             "channels": len(self.bridge.state())})
        else:
            self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        path = self.path.split("?")[0]
        if path not in ("/turn", "/idle", "/recall", "/decay"):
            self._send(404, {"ok": False, "error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            data = json.loads(raw.decode("utf-8") or "{}")
        except Exception as e:  # noqa: BLE001
            self._send(400, {"ok": False, "error": f"bad json: {e}"})
            return

        # 主动性：宿主定时问一句，拿回由头
        if path == "/idle":
            r = self.bridge.idle(
                chat=str(data.get("chat") or "default"),
                user=str(data.get("user") or "主人"),
                relation=str(data.get("relation") or "owner"),
                occasion=str(data.get("occasion") or "闲聊"),
                group=bool(data.get("group", False)),
                take=bool(data.get("take", True)),
            )
            self._send(200, {"ok": True, **r})
            return
        if path == "/recall":
            topic = (data.get("topic") or "").strip()
            r = self.bridge.recall(str(data.get("chat") or "default"), topic,
                                   str(data.get("relation") or "owner"))
            self._send(200, {"ok": True, **r})
            return
        if path == "/decay":
            self.bridge.decay()
            self._send(200, {"ok": True})
            return

        text = (data.get("text") or "").strip()
        if not text:
            self._send(400, {"ok": False, "error": "text is required"})
            return

        try:
            r = self.bridge.turn(
                text,
                chat=str(data.get("chat") or "default"),
                user=str(data.get("user") or "主人"),
                occasion=str(data.get("occasion") or "闲聊"),
                relation=str(data.get("relation") or "owner"),
                can=bool(data.get("can", True)),
                apply=bool(data.get("apply", True)),
            )
        except Exception as e:  # noqa: BLE001
            self._send(500, {"ok": False, "error": repr(e)})
            return

        self._send(200, {
            "ok": True,
            "prompt": r["prompt"],
            "temperature": r["temperature"],
            "temperature_label": r["temperature_label"],
            "turn": r["turn"],
            "reply_shape": r["reply_shape"],
            "abstract": r["abstract"],
            "label": r["label"],
            "intent": r["intent"],
            "state": {k: round(v, 3) for k, v in r["state"].items()},
        })

    def log_message(self, fmt: str, *args) -> None:  # 静音，别把标准输出刷满
        pass


def serve(host: str = HOST, port: int = PORT, persona: str | None = None) -> None:
    bridge = Bridge(persona=persona)
    Handler.bridge = bridge
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"大肥鱼情绪服务已启动 http://{host}:{port}  人设 {bridge.persona}")
    print("POST /turn | /idle | /recall | /decay    GET /health    Ctrl+C 退出")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        httpd.server_close()
        bridge.close()


def main(argv: list[str]) -> int:
    host = argv[1] if len(argv) > 1 else HOST
    port = int(argv[2]) if len(argv) > 2 else PORT
    persona = argv[3] if len(argv) > 3 else None
    serve(host, port, persona)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
