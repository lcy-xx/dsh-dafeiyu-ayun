# dsh-dafeiyu · 大肥鱼的处境层

给 DSH 上的 AI 角色装一层「此刻」：她开口之前，先知道自己现在几点、在干什么、心情怎样、跟你熟到哪一步。**只给处境，不给人设。**

人设是你自己写的，归你自己的 SOUL / 角色设定管。这个插件一个字都不掺，所以换哪条鱼、换哪个人设都能用。

## 它解决什么

没有这一层，角色每轮都是「零处境」开口：不知道现在是深夜还是下午，不知道自己刚被夸过还是刚被顶过，跟谁都一个语气。加了一堆规则去约束，反而更僵——她像在照单执行。

这一层只做一件事：把**会改变说话方式的那几行**放进上下文，其余全部留白。

装好之后，每轮拼出来大概是这样（lite 档，60 字上下）：

```
现在是22:56，你在关灯躺着。
心情：心里是亮的。
跟他：他是主人，不用客气。
这人在她心里：顺眼，还没到能把事托给他的地步。
```

## 装法

前提：DSH 桌面版，本机有 Python 3.8+（`python --version` 能出版本即可）。

1. 把这个目录放到任意位置，比如 `E:\dsh-plugins\dsh-dafeiyu`。

2. 在你的 profile 目录（`C:\Users\<你>\.dsh\profiles\desktop`）里做三件事：

   - `package.json` 的 `dependencies` 加一行：
     ```json
     "dsh-dafeiyu": "link:E:/dsh-plugins/dsh-dafeiyu"
     ```
   - `package.json` 的 `dsh.profile.bundles` 数组里加一项：`"dsh-dafeiyu"`
   - 在 `node_modules` 下建一个指向插件目录的目录联接：
     ```powershell
     New-Item -ItemType Junction -Path "$env:USERPROFILE\.dsh\profiles\desktop\node_modules\dsh-dafeiyu" -Target "E:\dsh-plugins\dsh-dafeiyu"
     ```

3. 在 `cordis.patch.yml` 里给参数（不给文件路径，路径由 bundle 解析）：

   ```yaml
   - id: dafeiyu
     config:
       python: python
       user: 主人
       chat: default
       level: lite
   ```

4. 重启 DSH。日志在 `C:\Users\<你>\.dsh\dafeiyu.log`，看到 `处境注入已挂上` 就是成功。

## 配置

| 键 | 默认 | 含义 |
|---|---|---|
| `python` | `python` | 调哪个解释器 |
| `venv` | 空 | 用虚拟环境时填 `python.exe` 的完整路径，优先于 `python` |
| `user` | `主人` | 宿主里怎么称呼说话的人 |
| `chat` | `default` | 会话标识。换一个就等于换一本「跟你熟到哪」的账 |
| `occasion` | `闲聊` | 场合，`闲聊` / `正经` |
| `level` | `lite` | `lite` 只给四行；`full` 给完整处境（二百字上下，含白话档、忌口清单、走向判断） |
| `maxChars` | `600` | 超过这个字数的消息不掺和（贴代码、长文不必每轮跑一遍） |
| `timeout` | `20000` | 单次调用超时（毫秒） |

## 两层结构

- **外壳**：`lib/index.js`，Cordis 插件，挂在 `systemPrompt` 上，每轮同步调一次 Python 子进程。
- **内核**：`py/`，纯 Python，掌管情绪状态、人物档案、好恶、走向，落 SQLite。可以单独跑：`python -m core.dsh_scene`，喂一行 JSON 进去，吐一段处境出来。

内核不依赖 DSH，也不依赖任何模型，可以接到别的宿主上。外壳出任何问题都只返回空串，不会让整轮对话崩掉。

## 许可

MIT。
