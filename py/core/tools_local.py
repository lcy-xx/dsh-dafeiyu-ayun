"""她能用的五个手：看文件、写文件、跑命令、开程序、订闹钟。

每个手进门先过 Guard，过了才动。她碰不到 Guard 本身，也改不了它。
宿主只要把 TOOLS 里的函数注册进 function calling 就行。
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import threading
import time

from .guard import Guard

SANDBOX = os.path.expanduser("~/yu_play")
IS_WIN = os.name == "nt"
ALARM_SQL = """
create table if not exists alarm(
    id integer primary key, at real, text text, done int default 0, by text default 'yu')
"""

# 允许她开的程序，别的一律不开
APPS = {
    "浏览器": "xdg-open http://",
    "文件": "xdg-open",
    "记事本": "gedit",
    "音乐": "xdg-open",
    "计算器": "gnome-calculator",
    "截图": "gnome-screenshot",
}

# Windows 上 xdg-open / gedit 这些名字不存在，换成系统自带的那几个
if IS_WIN:
    APPS.update({
        "浏览器": "start",
        "文件": "explorer",
        "记事本": "notepad",
        "音乐": "start",
        "计算器": "calc",
        "截图": "SnippingTool",
    })


class Hands:
    def __init__(self, conn: sqlite3.Connection | None = None, guard: Guard | None = None):
        self.conn = conn
        self.g = guard or Guard(conn)
        if conn is not None:
            conn.executescript(ALARM_SQL)
            conn.commit()
        os.makedirs(SANDBOX, exist_ok=True)

    # ---- 看 ----
    def read_file(self, path: str, limit: int = 4000) -> dict:
        ok, why = self.g.check_read(path)
        if not ok:
            return {"ok": False, "why": why}
        p = os.path.expanduser(path)
        if not os.path.isfile(p):
            return {"ok": False, "why": "没有这个文件"}
        try:
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                return {"ok": True, "text": f.read(limit)}
        except OSError as e:
            return {"ok": False, "why": str(e)}

    # ---- 写 ----
    def write_file(self, path: str, text: str) -> dict:
        ok, why = self.g.check_write(path)
        if not ok:
            if why.startswith("这是主人写好的"):
                pid = self.g.ask_owner("write", self.g._abs(path), text[:80])
                return {"ok": False, "why": why, "need_owner": True, "pending_id": pid}
            return {"ok": False, "why": why}
        p = os.path.expanduser(path)
        os.makedirs(os.path.dirname(p) or SANDBOX, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return {"ok": True, "path": p, "bytes": len(text.encode())}

    # ---- 跑 ----
    def run(self, cmd: str, timeout: int = 30) -> dict:
        ok, why = self.g.check_cmd(cmd)
        if not ok:
            return {"ok": False, "why": why}
        os.makedirs(SANDBOX, exist_ok=True)
        try:
            if IS_WIN:
                # Windows 上 dir / type 这些是 cmd 内建，必须过一层 cmd。
                # 管道和重定向已在 guard 里挡掉，这里 shell=True 不额外放大口子。
                r = subprocess.run(cmd, capture_output=True, text=True,
                                   timeout=timeout, cwd=SANDBOX, shell=True)
            else:
                import shlex
                parts = [os.path.expanduser(x) for x in shlex.split(cmd)]
                r = subprocess.run(parts, capture_output=True, text=True,
                                   timeout=timeout, cwd=SANDBOX)
            return {"ok": r.returncode == 0, "code": r.returncode,
                    "out": (r.stdout or "")[:4000], "err": (r.stderr or "")[:1500]}
        except subprocess.TimeoutExpired:
            return {"ok": False, "why": "跑太久了，掐了"}
        except OSError as e:
            return {"ok": False, "why": str(e)}

    # ---- 开 ----
    def open_app(self, name: str, arg: str = "") -> dict:
        base = APPS.get(name)
        if base is None:
            return {"ok": False, "why": f"没有「{name}」这个程序"}
        cmd = [base, arg] if arg else [base]
        try:
            if IS_WIN:
                line = base + (f' "{arg}"' if arg else "")
                subprocess.Popen(f'start "" {line}', shell=True,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {"ok": True, "opened": name}
        except OSError as e:
            return {"ok": False, "why": str(e)}

    # ---- 闹钟 ----
    def alarm(self, at: float, text: str) -> dict:
        if self.conn is None:
            return {"ok": False, "why": "没有库"}
        if at < time.time() - 60:
            return {"ok": False, "why": "这个点已经过了"}
        if at > time.time() + 86400 * 30:
            return {"ok": False, "why": "超过三十天的先别订"}
        cur = self.conn.execute("insert into alarm(at,text) values(?,?)", (at, text))
        self.conn.commit()
        return {"ok": True, "id": cur.lastrowid, "at": at}

    def alarms(self) -> list:
        if self.conn is None:
            return []
        rows = self.conn.execute(
            "select id,at,text from alarm where done=0 order by at").fetchall()
        return [{"id": r[0], "at": r[1], "text": r[2]} for r in rows]

    def cancel(self, aid: int) -> dict:
        if self.conn is None:
            return {"ok": False, "why": "没有库"}
        self.conn.execute("update alarm set done=1 where id=?", (aid,))
        self.conn.commit()
        return {"ok": True}

    def _due(self) -> list:
        if self.conn is None:
            return []
        return self.conn.execute(
            "select id,text from alarm where done=0 and at<=?", (time.time(),)).fetchall()

    def tick_alarms(self, fire) -> int:
        """宿主每分钟调一次；fire(text) 就是把这句话交给她去说。"""
        n = 0
        for aid, text in self._due():
            try:
                fire(text)
            finally:
                self.conn.execute("update alarm set done=1 where id=?", (aid,))
                self.conn.commit()
                n += 1
        return n

    def loop_alarms(self, fire, every: int = 30) -> threading.Thread:
        def run():
            while True:
                try:
                    self.tick_alarms(fire)
                except Exception:
                    pass
                time.sleep(every)
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t


TOOLS = {
    "read_file": {"fn": "read_file", "desc": "看一个文件的内容",
                  "args": {"path": "路径"}},
    "write_file": {"fn": "write_file", "desc": "写文件；主人写好的文件要申请",
                   "args": {"path": "路径", "text": "内容"}},
    "run": {"fn": "run", "desc": "跑一条命令，不能带管道和重定向",
            "args": {"cmd": "命令"}},
    "open_app": {"fn": "open_app", "desc": "打开一个程序",
                 "args": {"name": "浏览器/文件/记事本/音乐/计算器/截图", "arg": "可选"}},
    "alarm": {"fn": "alarm", "desc": "订闹钟，at 是 unix 时间戳",
              "args": {"at": "时间戳", "text": "到点要说什么"}},
}


def _demo() -> int:
    import tempfile
    conn = sqlite3.connect(":memory:")
    h = Hands(conn)
    ok = fail = 0

    def case(name, cond):
        nonlocal ok, fail
        ok, fail = (ok + 1, fail) if cond else (ok, fail + 1)
        print("✓" if cond else "✗", name)

    case("写自己地盘", h.write_file("~/yu_play/note.txt", "hello")["ok"])
    case("读回来", h.read_file("~/yu_play/note.txt").get("text") == "hello")
    proj = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    case("读项目文件", h.read_file(os.path.join(proj, "core", "__init__.py"))["ok"])
    # 要申请的那条只看路径落在哪个区，跟这个文件在不在无关；
    # 项目本身若就摆在下载目录里，就退回用 ~/Doubao 下的路径来验。
    probe = os.path.join(proj, "README.md")
    if h.g.zone(probe) != "protect":
        probe = os.path.join(os.path.expanduser("~/Doubao"), "probe.md")
    r = h.write_file(probe, "x")
    case("改项目文件要申请", r.get("need_owner") and r.get("pending_id"))
    case("跑 ls", h.run("dir" if IS_WIN else "ls ~/yu_play")["ok"])
    case("跑 rm -rf /", not h.run("rm -rf /")["ok"])
    case("开不存在的程序", not h.open_app("挖矿")["ok"])
    case("订闹钟", h.alarm(time.time() + 60, "提醒他喝水")["ok"])
    case("订过去的点", not h.alarm(time.time() - 600, "x")["ok"])
    got = []
    time.sleep(0.01)
    conn.execute("update alarm set at=?", (time.time() - 1,))
    conn.commit()
    h.tick_alarms(got.append)
    case("到点会响", got == ["提醒他喝水"])
    case("响过不再响", h.tick_alarms(got.append) == 0)
    print(f"\n{ok}/{ok + fail} 通过")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    import sys
    sys.exit(_demo())
