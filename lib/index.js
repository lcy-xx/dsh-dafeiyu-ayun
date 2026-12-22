/**
 * dsh-dafeiyu —— 大肥鱼的处境层。
 *
 * 她这一套 Python 只出「处境」，不出句子，也不出人设：
 *   现在几点、在干什么、心情如何、跟你是谁、这会儿说话该散还是该收。
 * 人设归 DSH 那边（SOUL）管，这里一个字都不重复——同一份人设讲两遍，
 * 模型反而会念岔，人味就先丢了。
 *
 * 插件形状（cordis）：
 *   export const name   = 'dafeiyu'
 *   export const inject = ['systemPrompt']
 *   export function apply(ctx, config)
 *
 * 走的是同步子进程：宿主拿系统提示的时机是同步的，spawnSync 能把这层接住。
 * 一轮多花两三百毫秒，模型本身要几秒，感知不到；出问题一律返回空串，
 * 绝不因为她心情算不出来就把整轮对话搞崩。
 */
import { spawnSync } from 'node:child_process'
import { appendFileSync, existsSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

export const name = 'dafeiyu'
export const inject = ['systemPrompt']

const 插件根 = dirname(dirname(fileURLToPath(import.meta.url)))
const py根 = join(插件根, 'py')
const 入口 = join(py根, 'core', 'dsh_scene.py')

const 默认配置 = {
  python: 'python',
  venv: '',
  user: '主人',
  chat: 'default',
  occasion: '闲聊',
  timeout: 20000,
  maxChars: 600,
  // full 给完整处境（二百多字）；lite 只给四行（几十字），剩下让模型自己长
  level: 'lite',
}

/** 日志只往文件里写，不往控制台吐，免得刷屏 */
function 日志(文本) {
  try {
    const home = process.env.DSH_HOME || join(homedir(), '.dsh')
    appendFileSync(join(home, 'dafeiyu.log'), `[${new Date().toISOString()}] ${文本}\n`)
  } catch {
    /* 日志失败不影响主链路 */
  }
}

/** 宿主消息体里的正文（字符串 / parts 数组 / content 数组，三种都见过） */
function 取文本(payload) {
  if (!payload) return ''
  if (typeof payload === 'string') return payload
  const parts = payload.parts || payload.content || payload.message
  if (typeof parts === 'string') return parts
  if (Array.isArray(parts)) {
    return parts
      .map((p) => {
        if (typeof p === 'string') return p
        if (p && typeof p.text === 'string') return p.text
        return ''
      })
      .join('\n')
  }
  if (typeof payload.text === 'string') return payload.text
  return ''
}

/** 会话里最后一条「真人说的」消息；宿主自己注入的上下文要跳过 */
function 最后用户消息(session) {
  try {
    if (!session || typeof session.snapshotEvents !== 'function') return ''
    const events = session.snapshotEvents() || []
    for (let i = events.length - 1; i >= 0; i--) {
      const e = events[i]
      const kind = e && (e.type || e.kind)
      if (kind !== 'user/message') continue
      const payload = e.payload !== undefined ? e.payload : e.data
      const src = payload && payload.source && payload.source.kind ? String(payload.source.kind) : ''
      if (src && src !== 'user') continue
      const txt = 取文本(payload)
      if (txt) return txt
    }
  } catch {
    /* 结构对不上就当没听见 */
  }
  return ''
}

/** 会话对象在不同宿主版本里挂的位置不太一样，挨个试一遍 */
function 找会话(context) {
  return context?.agent?.session || context?.session || context?.agent?.conversation || null
}

/** 同一句话在几秒内被问两次时，直接给上次的结果，别把情绪重复算一遍 */
let 上次 = { 文本: '', 时间: 0, 结果: '' }

function 算处境(文本, 配置) {
  const 现在 = Date.now()
  const 档位 = String(配置.level || 'full').toLowerCase()
  if (上次.文本 === 文本 && 上次.档位 === 档位 && 现在 - 上次.时间 < 5000) return 上次.结果

  const 解释器 = 配置.venv || 配置.python
  const 起 = Date.now()
  let r
  try {
    r = spawnSync(解释器, ['-m', 'core.dsh_scene'], {
      cwd: py根,
      input: JSON.stringify({
        text: 文本,
        user: 配置.user,
        chat: 配置.chat,
        occasion: 配置.occasion,
        level: 档位,
      }),
      encoding: 'utf8',
      timeout: 配置.timeout,
      windowsHide: true,
      env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' },
    })
  } catch (e) {
    日志(`起不动 Python（${解释器}）：${e?.message ?? e}`)
    上次 = { 文本, 档位, 时间: 现在, 结果: '' }
    return ''
  }
  const 耗时 = Date.now() - 起

  if (r.error) {
    日志(`调 Python 失败（${耗时}ms）：${r.error.message}`)
    上次 = { 文本, 档位, 时间: 现在, 结果: '' }
    return ''
  }

  const 出 = String(r.stdout || '').trim()
  let 数据 = null
  try {
    const 最后一行 = 出.split(/\r?\n/).filter(Boolean).pop() || '{}'
    数据 = JSON.parse(最后一行)
  } catch {
    数据 = null
  }

  if (!数据 || !数据.ok) {
    日志(`没拿到处境（${耗时}ms）：${String(r.stderr || 出).slice(-400)}`)
    上次 = { 文本, 档位, 时间: 现在, 结果: '' }
    return ''
  }

  const 处境 = String(数据.scene || '').trim()
  上次 = { 文本, 档位, 时间: 现在, 结果: 处境 }
  日志(`处境[${档位}] ${耗时}ms / ${处境.length} 字`)
  return 处境
}

export function apply(ctx, rawConfig) {
  const 配置 = { ...默认配置, ...(rawConfig || {}) }

  if (!existsSync(入口)) {
    日志(`找不到 Python 入口，插件不启用：${入口}`)
    return
  }

  try {
    ctx.effect(() => ctx.systemPrompt.context({
      name: 'dafeiyu:scene',
      order: 900,
      text: (context) => {
        try {
          const 会话 = 找会话(context)
          const 文本 = 最后用户消息(会话)
          if (!文本) return ''
          if (文本.length > 配置.maxChars) return ''
          const 处境 = 算处境(文本, 配置)
          if (!处境) return ''
          return `[你此刻]\n${处境}`
        } catch (e) {
          日志(`拼处境出错：${e?.stack ?? e}`)
          return ''
        }
      },
    }))
    日志(`处境注入已挂上（python=${配置.venv || 配置.python}）`)
  } catch (e) {
    日志(`挂载失败：${e?.stack ?? e}`)
  }
}
