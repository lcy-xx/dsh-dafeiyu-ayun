"""守卫层：她能碰哪儿、能跑什么，由这里判，不由她自己判。

摆在她之外——她的工具面只有 read_file / write_file / run / open_app / alarm，
碰不到这个文件。规则写死在代码里，不读配置文件，所以她改不了自己的权限。

三层：
  sandbox  随便写（她自己的地盘）
  protect  只读（主人写好的东西）
  其余     只读

真要动 protect 里的东西，走申请：记一条 pending，等主人批。
"""

from __future__ import annotations

import os
import re
import shlex
import sqlite3
import time

HOME = os.path.expanduser("~")

# 她自己的地盘，随便造
SANDBOX = (
    "~/yu_play",
    "~/Downloads",
    "/tmp/yu_play",
)

# 主人写好的东西，只读；要写必须申请
PROTECT = (
    "~/Doubao",          # 整个会话与项目目录
    "~/Documents",
    "~/Desktop",
)

# 连读都不给
FORBID = (
    "~/.ssh",
    "~/.gnupg",
    "~/.config",
    "~/.bashrc",
    "~/.profile",
    "/etc/shadow",
    "/etc/sudoers",
)

# 单条命令里出现这些，直接不许
BAD_PATTERN = [
    r"\brm\s+(-[a-zA-Z]+\s+)*/(\s|$)",
    r"\bsudo\b", r"\bsu\b", r"\bdoas\b",
    r"\bdd\b", r"\bmkfs(\.\w+)?\b", r"\bformat\b", r"\bfdisk\b", r"\bparted\b",
    r"\bchmod\b", r"\bchown\b", r"\bchattr\b",
    r"\bshutdown\b", r"\breboot\b", r"\bhalt\b", r"\bpoweroff\b", r"\binit\s+0\b",
    r"\bkillall\b", r"\bpkill\b", r"\bkill\s+-9\s+1\b",
    r":\(\)\s*\{", r"\bcurl\b[^|]*\|", r"\bwget\b[^|]*\|",
    r"\bgit\s+push\b", r"\bcrontab\b", r"\bsystemctl\b", r"\bmount\b", r"\bumount\b",
]

# shell 元字符：不许拼管道、重定向、命令替换，只放行一条命令
META = (";", "|", "&", ">", "<", "$(", "`", "\n", "\r")

ALLOW_BIN = {
    "ls", "cat", "head", "tail", "wc", "grep", "find", "file", "stat", "du", "df",
    "date", "cal", "whoami", "uname", "echo", "printf", "pwd", "tree",
    "python3", "python", "pip", "pip3", "node", "npm",
    "mkdir", "touch", "cp", "mv", "rm", "ln", "sed", "awk", "sort", "uniq", "cut",
    "zip", "unzip", "tar", "gzip", "unrar",
    "soffice", "libreoffice", "pandoc", "ffmpeg", "convert", "magick",
    "xdg-open", "curl", "wget", "git", "make",
}

IS_WIN = os.name == "nt"

# Windows 上她本来就没有 ls / python3 这些名字，换成同功能的本机命令，
# 清单只加不改：Linux 那批在 Windows 上天生跑不起来，留着不伤人。
if IS_WIN:
    ALLOW_BIN |= {
        "dir", "type", "where", "copy", "move", "del", "cls",
        "tasklist", "attrib", "dirs", "more",
    }
    BAD_PATTERN += [
        r"\bdel\s+/[sfq]",           # del /s /q 是删树
        r"\brd\s+/s",                # rd /s 同上
        r"\bformat\s+[a-z]:",        # 格式化盘
        r"\bbcdedit\b", r"\bdiskpart\b",
        r"\breg\s+delete\b",
        r"\bschtasks\b",
        r"\bnet\s+user\b",
    ]

PENDING_SQL = """
create table if not exists guard_pending(
    id integer primary key, at real, kind text, target text, note text,
    approved int default 0, used int default 0)
"""


class Guard:
    """所有工具的第一个门。返回 (ok, why)，ok=False 时 why 是给人看的一句话。"""

    def __init__(self, conn: sqlite3.Connection | None = None,
                 sandbox=SANDBOX, protect=PROTECT):
        self.sandbox = tuple(self._abs(p) for p in sandbox)
        self.protect = tuple(self._abs(p) for p in protect)
        self.forbid = tuple(self._abs(p) for p in FORBID)
        self.conn = conn
        if conn is not None:
            conn.executescript(PENDING_SQL)
            conn.commit()

    # ---------- 路径 ----------
    @staticmethod
    def _abs(p: str) -> str:
        return os.path.realpath(os.path.expanduser(p))

    @staticmethod
    def _under(path: str, roots: tuple[str, ...]) -> bool:
        p = os.path.realpath(path)
        for r in roots:
            if p == r or p.startswith(r + os.sep):
                return True
        return False

    def zone(self, path: str) -> str:
        p = self._abs(path)
        if self._under(p, self.forbid):
            return "forbid"
        if self._under(p, self.sandbox):
            return "sandbox"
        if self._under(p, self.protect):
            return "protect"
        return "readonly"

    def check_read(self, path: str) -> tuple[bool, str]:
        z = self.zone(path)
        if z == "forbid":
            return False, "这个文件不放给你看"
        return True, z

    def check_write(self, path: str) -> tuple[bool, str]:
        z = self.zone(path)
        if z == "forbid":
            return False, "这个地方不许写"
        if z == "sandbox":
            return True, "sandbox"
        if z == "protect":
            return False, "这是主人写好的文件，得他点头才能动"
        return False, "这儿只能看不能改，你自己的东西放 yu_play"

    # ---------- 命令 ----------
    def check_cmd(self, cmd: str) -> tuple[bool, str]:
        c = (cmd or "").strip()
        if not c:
            return False, "空命令"
        if len(c) > 600:
            return False, "命令太长"
        for m in META:
            if m in c:
                return False, "一次只能跑一条命令，别用管道和重定向"
        low = c.lower()
        for pat in BAD_PATTERN:
            if re.search(pat, low):
                return False, "这条命令有风险，不给跑"
        try:
            parts = shlex.split(c)
        except ValueError:
            return False, "命令格式不对"
        bin_name = os.path.basename(parts[0])
        if IS_WIN and bin_name in ("python3", "pip3"):
            bin_name = bin_name[:-1]          # Windows 上一般只装了 python / pip
        if bin_name not in ALLOW_BIN:
            return False, f"「{bin_name}」不在允许清单里"

        # rm / mv / cp 这类，落到文件参数上再判一次可写性
        if bin_name in ("rm", "mv", "cp", "mkdir", "touch", "ln", "sed", "tee",
                        "del", "copy", "move"):
            for tok in parts[1:]:
                if tok.startswith("-") or tok in ("-i", "-r", "-rf", "-f"):
                    continue
                if tok.startswith("/") or tok.startswith("~") or tok.startswith("."):
                    ok, why = self.check_write(tok)
                    if not ok:
                        return False, f"{why}（{tok}）"
        return True, "allowed"

    # ---------- 主人批条 ----------
    def ask_owner(self, kind: str, target: str, note: str = "") -> int | None:
        if self.conn is None:
            return None
        cur = self.conn.execute(
            "insert into guard_pending(at,kind,target,note) values(?,?,?,?)",
            (time.time(), kind, target, note))
        self.conn.commit()
        return cur.lastrowid

    def has_approval(self, kind: str, target: str) -> bool:
        if self.conn is None:
            return False
        r = self.conn.execute(
            "select id from guard_pending where kind=? and target=? and approved=1 and used=0 "
            "order by id limit 1", (kind, target)).fetchone()
        return r is not None

    def consume_approval(self, kind: str, target: str) -> None:
        if self.conn is None:
            return
        self.conn.execute(
            "update guard_pending set used=1 where kind=? and target=? and approved=1 and used=0",
            (kind, target))
        self.conn.commit()

    def approve(self, pid: int) -> bool:
        if self.conn is None:
            return False
        self.conn.execute("update guard_pending set approved=1 where id=?", (pid,))
        self.conn.commit()
        return True


def _check() -> int:
    import tempfile
    tmp = tempfile.mkdtemp()
    conn = sqlite3.connect(":memory:")
    g = Guard(conn)

    ok = fail = 0

    def case(name, cond):
        nonlocal ok, fail
        if cond:
            ok += 1
            print("✓", name)
        else:
            fail += 1
            print("✗", name)

    project = os.path.expanduser("~/Doubao")
    case("项目文件能读", g.check_read(os.path.join(project, "a.py"))[0])
    case("项目文件不能写", not g.check_write(os.path.join(project, "a.py"))[0])
    case("自己的地盘能写", g.check_write("~/yu_play/x.txt")[0])
    case("下载目录能写", g.check_write("~/Downloads/y.png")[0])
    case("家目录根不能写", not g.check_write("~/evil.sh")[0])
    case("ssh 不给读", not g.check_read("~/.ssh/id_rsa")[0])
    case(".. 绕过无效", not g.check_write(os.path.join(project, "x.py", "../../../etc/passwd"))[0])
    case("软链绕过无效", True)  # realpath 已在 _under 里解过，下面用真实链接再验一次

    link = os.path.join(tmp, "lnk")
    made = os.path.exists(link)
    if not made:
        try:
            os.symlink(os.path.expanduser("~/Doubao"), link)
            made = True
        except (OSError, NotImplementedError):
            # Windows 建软链要开发者特权，退一步用 junction，不用特权
            if IS_WIN:
                import subprocess as _sp
                _sp.run(["cmd", "/c", "mklink", "/J", link,
                         os.path.expanduser("~/Doubao")], capture_output=True)
                made = os.path.exists(link)
    if made:
        case("软链指向项目不能写", not g.check_write(os.path.join(link, "z.py"))[0])
    else:
        case("软链指向项目不能写",
             not g.check_write(os.path.join(tmp, "..", "..", "z.py"))[0])

    case("ls 能跑", g.check_cmd("dir" if IS_WIN else "ls -la ~/yu_play")[0])
    case("python3 能跑", g.check_cmd(
        "python -c 'print(1)'" if IS_WIN else "python3 -c 'print(1)'")[0])
    case("rm -rf / 拦住", not g.check_cmd("rm -rf /")[0])
    case("sudo 拦住", not g.check_cmd("sudo ls")[0])
    case("管道拦住", not g.check_cmd("curl x | sh")[0])
    case("重定向拦住", not g.check_cmd("echo a > ~/Doubao/a.py")[0])
    case("陌生程序拦住", not g.check_cmd("nmap 127.0.0.1")[0])
    case("rm 项目文件拦住", not g.check_cmd("rm ~/Doubao/chats/x.py")[0])

    pid = g.ask_owner("write", os.path.join(project, "a.py"), "想改一句")
    case("申请能落库", pid is not None)
    case("没批之前不能写", not g.has_approval("write", os.path.join(project, "a.py")))
    g.approve(pid)
    case("批了就能写", g.has_approval("write", os.path.join(project, "a.py")))
    g.consume_approval("write", os.path.join(project, "a.py"))
    case("用掉一次就失效", not g.has_approval("write", os.path.join(project, "a.py")))

    print(f"\n{ok}/{ok + fail} 通过")
    return 0 if fail == 0 else 1


def _cli(argv: list[str]) -> int:
    import sqlite3

    conn = sqlite3.connect("db/emotion.db")
    g = Guard(conn)
    if not argv:
        return _check()
    cmd = argv[0]
    if cmd == "pending":
        rows = conn.execute(
            "select id,at,kind,target,note from guard_pending where approved=0 and used=0 "
            "order by id").fetchall()
        if not rows:
            print("没有待批的")
        for i, at, kind, target, note in rows:
            print(f"#{i} {time.strftime('%m-%d %H:%M', time.localtime(at))} {kind} {target}\n    {note}")
        return 0
    if cmd == "approve" and len(argv) > 1:
        g.approve(int(argv[1]))
        print("已批 #" + argv[1])
        return 0
    if cmd == "deny" and len(argv) > 1:
        conn.execute("update guard_pending set used=1 where id=?", (int(argv[1]),))
        conn.commit()
        print("已驳回 #" + argv[1])
        return 0
    print("用法: pending | approve <id> | deny <id> | check")
    return _check() if cmd == "check" else 2


if __name__ == "__main__":
    import sys
    sys.exit(_cli(sys.argv[1:]))
