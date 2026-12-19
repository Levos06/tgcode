// tgcode — зеркало OpenCode → Telegram.
// Для каждой сессии — топик в супергруппе «OpenCode». Тексты ассистента
// отправляет бот; промпты хозяина из десктопа шлёт тоже бот, помечая «💬 <owner_label>».
// Промпты, пришедшие из самого Telegram, не дублируются.
// Обратное направление (топик → сессия) — демон daemon/tg_mirror.py.
// Состояние: $TGCODE_HOME (по умолчанию ~/.config/tgcode)/{config,topics,injected,permissions}.json

import { readFileSync, writeFileSync, mkdirSync, statSync, existsSync, unlinkSync, renameSync } from "node:fs"
import { homedir, tmpdir } from "node:os"
import { spawn } from "node:child_process"
import { fileURLToPath } from "node:url"
import { mdToTg } from "./md.js"

const HERE = fileURLToPath(new URL(".", import.meta.url))
const PYTHON = "/usr/bin/python3"

const DIR = process.env.TGCODE_HOME || `${homedir()}/.config/tgcode`
const CFG = `${DIR}/config.json`
const TOPICS = `${DIR}/topics.json`
const INJECTED = `${DIR}/injected.json`
const PERMS = `${DIR}/permissions.json`   // ключ кнопки → {sid, rid, topic, ts}; читает демон
// Токен бота: env TGCODE_BOT_TOKEN, иначе строка TG_TOKEN= в одном из файлов
const TOKEN_FILES = [process.env.TGCODE_TOKEN_FILE, `${DIR}/bot.env`].filter(Boolean) as string[]

type Any = Record<string, any>

function load(path: string, fallback: Any): Any {
  try { return JSON.parse(readFileSync(path, "utf8")) } catch { return fallback }
}
function save(path: string, value: Any) {
  mkdirSync(DIR, { recursive: true })
  const tmp = path + ".tmp"
  writeFileSync(tmp, JSON.stringify(value, null, 1))
  renameSync(tmp, path)
}
function token(): string {
  if (process.env.TGCODE_BOT_TOKEN) return process.env.TGCODE_BOT_TOKEN
  for (const file of TOKEN_FILES) {
    try {
      const m = readFileSync(file, "utf8").match(/^TG_TOKEN=(.+)$/m)
      if (m) return m[1].trim().replace(/^["']|["']$/g, "")
    } catch { /* следующий файл */ }
  }
  return ""
}
async function tg(method: string, params: Any): Promise<Any> {
  const t = token()
  if (!t) return null
  try {
    const r = await fetch(`https://api.telegram.org/bot${t}/${method}`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(params),
      signal: AbortSignal.timeout(15000),
    })
    const j = await r.json()
    if (!j.ok) console.error(`[tgcode] ${method}: ${j.description}`)
    return j.ok ? j.result : null
  } catch (e) {
    console.error(`[tgcode] ${method}: ${e}`)
    return null
  }
}
const esc = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")

export default {
  id: "tgcode",
  async setup(ctx: Any) {
    // config.json перечитывается по mtime: демон допишет chat_id,
    // когда Льва добавит бота в группу, — и зеркало оживает без перезапуска.
    let cfgMtime = 0
    let cfg: Any = {}
    function config(): Any {
      try {
        const m = statSync(CFG).mtimeMs
        if (m !== cfgMtime) { cfgMtime = m; cfg = load(CFG, {}) }
      } catch { cfg = {} }
      return cfg
    }

    async function topicFor(sid: string, title: string): Promise<number | null> {
      const c = config()
      const name = (title || "Без названия").replace(/\s+/g, " ").trim().slice(0, 120)
      const topics = load(TOPICS, {})
      if (topics[sid]?.topic) {
        if (topics[sid].title !== name) {
          topics[sid].title = name
          save(TOPICS, topics)
          await tg("editForumTopic", { chat_id: c.chat_id, message_thread_id: topics[sid].topic, name })
        }
        return topics[sid].topic
      }
      const t = await tg("createForumTopic", { chat_id: c.chat_id, name })
      if (!t?.message_thread_id) return null
      topics[sid] = { topic: t.message_thread_id, title: name }
      save(TOPICS, topics)
      return t.message_thread_id
    }

    async function post(topic: number, text: string, extra: Any = {}): Promise<boolean> {
      return !!await tg("sendMessage", {
        chat_id: config().chat_id, message_thread_id: topic, text,
        disable_web_page_preview: true, ...extra,
      })
    }

    // Ответ ассистента: Markdown → настоящий жирный/курсив/код в Telegram,
    // таблицы — ровной сеткой, сложные формулы — картинкой (matplotlib, локально).
    // Если Telegram не принял разметку — уходит простой текст, чтобы не терять сообщение.
    let seq = 0
    function renderFormula(latex: string, out: string): Promise<boolean> {
      return new Promise((resolve) => {
        try {
          const p = spawn(PYTHON, [HERE + "render_formula.py", out], { stdio: ["pipe", "ignore", "ignore"] })
          p.on("error", () => resolve(false))
          p.on("close", (code) => resolve(code === 0))
          p.stdin.end(latex)
        } catch { resolve(false) }
      })
    }
    async function tgPhoto(topic: number, bytes: Uint8Array): Promise<boolean> {
      const t = token()
      if (!t) return false
      const fd = new FormData()
      fd.append("chat_id", String(config().chat_id))
      fd.append("message_thread_id", String(topic))
      fd.append("photo", new Blob([bytes], { type: "image/png" }), "formula.png")
      try {
        const r = await fetch(`https://api.telegram.org/bot${t}/sendPhoto`, {
          method: "POST", body: fd, signal: AbortSignal.timeout(30000),
        })
        const j: Any = await r.json()
        if (!j.ok) console.error(`[tgcode] sendPhoto: ${j.description}`)
        return !!j.ok
      } catch (e) {
        console.error(`[tgcode] sendPhoto: ${e}`)
        return false
      }
    }
    async function send(sid: string, title: string, text: string) {
      const topic = await topicFor(sid, title)
      if (!topic) return
      // 1) Нативное rich-сообщение: Telegram сам рисует таблицы, формулы ($…$ и $$…$$),
      //    списки, цитаты и код; лимит 32 768 знаков. Markdown от модели уходит почти как есть.
      if (text.length <= 32000) {
        const ok = await tg("sendRichMessage", {
          chat_id: config().chat_id, message_thread_id: topic, rich_message: { markdown: text },
        })
        if (ok) return
      }
      // 2) Запасной путь: HTML-куски, сложные формулы картинкой (matplotlib, локально).
      for (const item of mdToTg(text) as Any[]) {
        if (item.type === "formula") {
          const out = `${tmpdir()}/tgcode-${process.pid}-${Date.now()}-${seq++}.png`
          if (await renderFormula(item.latex, out) && existsSync(out)) {
            const ok = await tgPhoto(topic, new Uint8Array(readFileSync(out)))
            try { unlinkSync(out) } catch { /* tmp */ }
            if (ok) continue
          }
          await post(topic, item.fallback, { parse_mode: "HTML" })
        } else {
          if (!await post(topic, item.html, { parse_mode: "HTML" })) await post(topic, item.raw)
        }
      }
    }

    const controller = new AbortController()
    // Плагин загружается в каждом проекте (location) отдельным экземпляром, а поток
    // событий общий. Зеркалит только экземпляр проекта самой сессии — иначе ответ
    // уходит в топик по числу загруженных проектов (19.12: пять копий подряд).
    const here = ctx.location?.directory
    const seen = new Set<string>()
    const WATCH = new Set([
      "session.text.ended", "session.inbox.delivered", "permission.asked",
      "session.execution.failed", "session.step.started", "session.text.delta",
    ])
    const typingAt = new Map<string, number>()

    // «бот печатает…» в топике, пока сессия работает (чат-экшн живёт ~5 с)
    async function typing(sid: string) {
      const last = typingAt.get(sid) ?? 0
      if (Date.now() - last < 4000) return
      const topic = load(TOPICS, {})[sid]?.topic
      if (!topic) return
      typingAt.set(sid, Date.now())
      await tg("sendChatAction", { chat_id: config().chat_id, message_thread_id: topic, action: "typing" })
    }

    // Запрос разрешения → сообщение в топике с кнопками; нажатие обрабатывает демон.
    async function askPermission(ev: Any, sid: string, title: string) {
      const rid = ev.data?.id ?? ev.data?.requestID ?? ev.data?.request?.id
      if (!rid) return
      let req: Any = ev.data?.request
      if (!req?.action) {
        try { req = await ctx.permission.get({ sessionID: sid, requestID: rid }) } catch { req = null }
      }
      if (!req) return
      const topic = await topicFor(sid, title)
      if (!topic) return
      const key = Date.now().toString(36) + Math.random().toString(36).slice(2, 6)
      const perms = load(PERMS, {})
      perms[key] = { sid, rid, topic, ts: Date.now() }
      for (const k of Object.keys(perms)) if (Date.now() - perms[k].ts > 86400000) delete perms[k]
      save(PERMS, perms)
      const res = (req.resources ?? []).slice(0, 6).map((r: string) => esc(r.length > 300 ? r.slice(0, 300) + "…" : r))
      const text = `⚠️ <b>Жду разрешения</b>\n<code>${esc(String(req.action ?? ""))}</code>`
        + (res.length ? `\n<blockquote expandable>${res.join("\n")}</blockquote>` : "")
        + (req.message ? `\n${esc(String(req.message).slice(0, 800))}` : "")
      await tg("sendMessage", {
        chat_id: config().chat_id, message_thread_id: topic, text, parse_mode: "HTML",
        disable_web_page_preview: true,
        reply_markup: { inline_keyboard: [[
          { text: "✅ Разрешить", callback_data: `perm|once|${key}` },
          { text: "🔁 Всегда", callback_data: `perm|always|${key}` },
          { text: "⛔ Отклонить", callback_data: `perm|reject|${key}` },
        ]] },
      })
    }

    ;(async () => {
      for await (const ev of ctx.event.subscribe({ signal: controller.signal })) {
        try {
          if (!WATCH.has(ev.type)) continue
          if (here && ev.location?.directory && ev.location.directory !== here) continue
          const live = ev.type !== "session.text.delta" && ev.type !== "session.step.started"
          if (live) {
            if (ev.id && seen.has(ev.id)) continue
            if (ev.id) {
              seen.add(ev.id)
              if (seen.size > 800) for (const k of seen) { seen.delete(k); if (seen.size <= 500) break }
            }
          }
          if (!config().chat_id) continue
          const sid = ev.data?.sessionID
          if (!sid) continue
          const info = await ctx.session.get({ sessionID: sid })
          if (!info || info.parentID) continue          // сабагентов не зеркалим
          if (ev.type === "session.text.delta" || ev.type === "session.step.started") {
            await typing(sid)
            continue
          }
          if (ev.type === "permission.asked") {
            await askPermission(ev, sid, info.title)
            continue
          }
          if (ev.type === "session.execution.failed") {
            const topic = load(TOPICS, {})[sid]?.topic
            if (!topic) continue
            const err = ev.data?.error?.message ?? ev.data?.error ?? ev.data?.message ?? ""
            await post(topic, `⚠️ <b>Сессия остановилась с ошибкой</b>`
              + (err ? `\n<blockquote expandable>${esc(String(err).slice(0, 800))}</blockquote>` : ""),
              { parse_mode: "HTML" })
            continue
          }
          if (ev.type === "session.text.ended") {
            const text = (ev.data.text ?? "").trim()
            if (text) await send(sid, info.title, text)
          } else {
            const msgs = await ctx.session.context({ sessionID: sid })
            const last = [...msgs].reverse().find((m: Any) => m.type === "user")
            const text = (last?.text ?? "").trim()
            if (!text) continue
            const inj = load(INJECTED, {})
            const j = inj[sid]
            if (j && j.text === text && Date.now() - j.ts < 180000) continue   // уже написано в ТГ
            // метка хозяина (owner_label в config.json) — по ней видно, чья это реплика
            const topic = await topicFor(sid, info.title)
            if (topic) await post(topic,
              `💬 <b>${esc(String(config().owner_label || "You"))}</b>\n<blockquote expandable>${esc(text.slice(0, 3500))}</blockquote>`,
              { parse_mode: "HTML" })
          }
        } catch (e) {
          console.error("[tgcode]", e)
        }
      }
    })()
    return () => controller.abort()
  },
}
