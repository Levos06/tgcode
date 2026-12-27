// tgcode — зеркало OpenCode → Telegram.
// Для каждой сессии — топик в супергруппе «OpenCode». Тексты ассистента
// отправляет бот; промпты хозяина из десктопа шлёт тоже бот, помечая «💬 <owner_label>».
// Промпты, пришедшие из самого Telegram, не дублируются.
// Сессии, которые породили другие сессии (через opencode CLI), и сабагенты — без топика и без зеркала.
// Обратное направление (топик → сессия) — демон daemon/tg_mirror.py.
// Состояние: $TGCODE_HOME (по умолчанию ~/.config/tgcode)/{config,topics,injected,permissions}.json

import { readFileSync, writeFileSync, mkdirSync, statSync, existsSync, unlinkSync, renameSync, openSync, readSync, closeSync, appendFileSync } from "node:fs"
import { homedir, tmpdir } from "node:os"
import { spawn } from "node:child_process"
import { fileURLToPath } from "node:url"
import { mdToTg, protectDollars, fixTables } from "./md.js"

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
// Когда системный туннель режет api.telegram.org по домену (26.12: «EOF occurred in violation of
// protocol»), демон переключается на прямой IP и пишет этот файл. Плагин — другой процесс —
// делает то же самое через curl --resolve: соединение с прямым адресом, SNI и проверка
// сертификата — по домену. Токен уходит curl через конфиг со stdin, а не в списке процессов.
const PIN_FLAG = `${DIR}/pin_telegram_ip`
// Дочерние сессии — порождены другими сессиями (не Львом): им топик не создаётся и они не зеркалятся,
// как сабагенты. sid → { at, why, title }
// Журнал решений зеркала по «💬» (что ушло в топик, что пропущено и почему): ~/.config/tgcode/echo.log
function trace(line: string) {
  try {
    const p = `${DIR}/echo.log`
    if (existsSync(p) && statSync(p).size > 2_000_000) writeFileSync(p, "")
    appendFileSync(p, `${new Date().toISOString()} ${line.replace(/\s*\n\s*/g, " ")}\n`)
  } catch { /* журнал не должен мешать зеркалу */ }
}

const CHILDREN = `${DIR}/children.json`
// Журнал сервера OpenCode: CLI пишет туда строку «cli starting» с аргументами — до того, как идёт запрос
const OC_LOG = process.env.TGCODE_OC_LOG || `${homedir()}/.local/share/opencode/log/opencode.log`

// Чем дочерняя сессия отличается от созданной Львом. Сессия порождает другую через CLI из своей
// shell-команды: «api post /api/session» (создать), «api post /api/session/<id>/prompt» (первый промпт),
// «run …». В данных сессии отметки нет (parentID бывает только у сабагентов), но CLI пишет в журнале
// сервера строку «cli starting» с аргументами — ДО запроса. Приложение и демон в CLI не ходят: у сессии,
// созданной Львом, у момента рождения таких строк нет.
// Окна: создание через CLI — ±3 с от рождения сессии; строка с её ID — от рождения до +60 с
// (позже ID сессии появляется у сторожей «run --session <id>» — это не рождение, их не учитываем).
// Возвращает причину («cli …») или null.
export function cliBirth(sid: string, created: number, log: string = OC_LOG): string | null {
  let text = ""
  try {
    const size = statSync(log).size, n = Math.min(size, 2_000_000)
    const fd = openSync(log, "r"), buf = Buffer.alloc(n)
    readSync(fd, buf, 0, n, size - n)
    closeSync(fd)
    text = buf.toString("utf8")
    text = text.slice(text.indexOf("\n") + 1)          // первая строка могла разрезаться
  } catch { return null }
  for (const m of text.matchAll(/timestamp=(\S+) level=\w+ run=\w+ message="cli starting"[^\n]*?args=("(?:[^"\\]|\\.)*") role=(\w+)/g)) {
    const dt = Date.parse(m[1]) - created
    if (!(dt >= -3000 && dt <= 60_000)) continue
    let args: string[] = []
    try { args = JSON.parse(JSON.parse(m[2])) } catch { continue }
    if (m[3] !== "cli") continue
    const shape = "cli " + args.filter((a) => !a.startsWith("{")).slice(0, 3).join(" ").replace(/ses_\w+/g, "ses_<id>").slice(0, 90)
    if (args.includes(sid) || args.some((a) => a.includes(`/session/${sid}`))) return shape
    if (Math.abs(dt) <= 3000 && args[0] === "api" && args[1] === "post" && args[2] === "/api/session") return shape
    if (Math.abs(dt) <= 3000 && args[0] === "run" && !args.includes("--session")) return shape
  }
  return null
}
function tgCurl(method: string, params: Any): Promise<Any> {
  return new Promise((resolve) => {
    const ip = String(load(PIN_FLAG, {}).ip || "")
    const t = token()
    if (!ip || !t) return resolve(null)
    const cfg = [
      `url = "https://api.telegram.org/bot${t}/${method}"`,
      `resolve = "api.telegram.org:443:${ip}"`,
      `header = "content-type: application/json"`,
      `request = "POST"`,
      `data = ${JSON.stringify(JSON.stringify(params))}`,
      `max-time = 30`, `silent`, `show-error`,
    ].join("\n") + "\n"
    let out = "", err = ""
    try {
      const p = spawn("curl", ["--config", "-"], { stdio: ["pipe", "pipe", "pipe"] })
      p.stdout.on("data", (d: Any) => (out += String(d)))
      p.stderr.on("data", (d: Any) => (err += String(d)))
      p.on("error", (e: Any) => { console.error(`[tgcode] curl ${method}: ${e}`); resolve(null) })
      p.on("close", (code: number) => {
        if (code !== 0) { console.error(`[tgcode] curl ${method} (${code}): ${err.slice(0, 200)}`); return resolve(null) }
        try {
          const j = JSON.parse(out)
          if (!j.ok) console.error(`[tgcode] curl ${method}: ${j.description}`)
          resolve(j.ok ? j.result : null)
        } catch (e) { console.error(`[tgcode] curl ${method}: ${e}`); resolve(null) }
      })
      p.stdin.end(cfg)
    } catch (e) { console.error(`[tgcode] curl ${method}: ${e}`); resolve(null) }
  })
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
    if (!existsSync(PIN_FLAG)) { console.error(`[tgcode] ${method}: ${e}`); return null }
    return tgCurl(method, params)      // домен недоступен — прямой IP, как у демона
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

    // Дочерняя сессия или нет: решается один раз, когда у сессии ещё нет топика, и хранится в children.json.
    // У сессии с готовым топиком решение не пересматривается — её мог создать Лев, а кормить сторож
    // через «run --session <id>». Если сессия совсем молодая и следов CLI пока нет, смотрим ещё раз через 1,5 с.
    function isChildKnown(sid: string): boolean { return !!load(CHILDREN, {})[sid] }
    async function isChild(sid: string, info: Any): Promise<boolean> {
      if (load(TOPICS, {})[sid]?.topic) return false
      const now = Date.now(), v = verdict.get(sid)
      if (v && (v.child || now < v.recheck)) return v.child
      const created = info.time?.created ?? now
      const why = cliBirth(sid, created)
      if (why) {
        const kids = load(CHILDREN, {})
        kids[sid] = { at: now, why, title: info.title }
        save(CHILDREN, kids)
        verdict.set(sid, { child: true, recheck: 0 })
        console.error(`[tgcode] дочерняя сессия — без топика: ${sid} (${why})`)
        return true
      }
      verdict.set(sid, { child: false, recheck: now - created < 30_000 ? now + 1500 : Infinity })
      return false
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
    // Доставка одного ответа. Возвращает false, если не ушло (сеть, Telegram недоступен):
    // тогда ответ попадает в очередь и повторяется, а не теряется (19.12: ответ,
    // готовый во время сбоя сети, пропадал безвозвратно).
    async function deliver(item: Any): Promise<boolean> {
      if (isChildKnown(item.sid)) return true           // дочерней сессии — ничего; из очереди убираем
      const topic = await topicFor(item.sid, item.title)
      if (!topic) return false
      // 1) Нативное rich-сообщение: Telegram сам рисует таблицы, формулы ($…$ и $$…$$),
      //    списки, цитаты и код; лимит 32 768 знаков. Markdown от модели уходит почти как есть.
      //    Доллары-не-формулы экранируются: Telegram иначе склеит «$4,55, остаток $6,72» в формулу.
      if (!item.from && item.text.length <= 32000) {
        if (await tg("sendRichMessage", {
          chat_id: config().chat_id, message_thread_id: topic, rich_message: { markdown: fixTables(protectDollars(item.text)) },
        })) return true
        item.from = 0        // разметку не приняли — идём запасным путём с начала
      }
      // 2) Запасной путь: HTML-куски, сложные формулы картинкой (matplotlib, локально).
      const parts = mdToTg(item.text) as Any[]
      for (let i = item.from ?? 0; i < parts.length; i++) {
        const part = parts[i]
        let ok = false
        if (part.type === "formula") {
          const out = `${tmpdir()}/tgcode-${process.pid}-${Date.now()}-${seq++}.png`
          if (await renderFormula(part.latex, out) && existsSync(out)) {
            ok = await tgPhoto(topic, new Uint8Array(readFileSync(out)))
            try { unlinkSync(out) } catch { /* tmp */ }
          }
          if (!ok) ok = await post(topic, part.fallback, { parse_mode: "HTML" })
        } else {
          ok = await post(topic, part.html, { parse_mode: "HTML" }) || await post(topic, part.raw)
        }
        if (!ok) { item.from = i; return false }     // ушло ровно до этого места
      }
      return true
    }
    async function send(sid: string, title: string, text: string) {
      const item = { sid, title, text, ts: Date.now() }
      if (await deliver(item)) { void voiceReply(sid, text); return }
      const box = load(OUTBOX_LOC, [])
      box.push(item)
      save(OUTBOX_LOC, box)
    }

    // Исходящее голосовое: если для топика включено «/voice on», ответ дублируется
    // голосовым сообщением. Синтез — локальный (tts/tts.py), настройки в config.tts.
    function expand(p: string) { return p.replace(/^~/, homedir()) }
    function speak(text: string): Promise<string | null> {
      const st = config().tts || {}
      mkdirSync(`${DIR}/out`, { recursive: true })
      const out = `${DIR}/out/voice-${process.pid}-${Date.now()}-${seq++}.ogg`
      // tts.py запускается системным python, а в окружение с mlx-audio перезапускается сам (--python)
      const args = [HERE + "../tts/tts.py", "--out", out, "--engine", st.engine || "auto"]
      for (const [key, flag] of [["python", "--python"], ["ref", "--ref"], ["ref_text", "--ref-text"], ["model", "--model"], ["voice", "--voice"]] as const) {
        if (st[key]) args.push(flag, expand(String(st[key])))
      }
      const ffmpeg = st.ffmpeg || (existsSync("/opt/homebrew/bin/ffmpeg") ? "/opt/homebrew/bin/ffmpeg" : "ffmpeg")
      args.push("--ffmpeg", ffmpeg)
      return new Promise((resolve) => {
        try {
          const p = spawn(existsSync("/usr/bin/python3") ? "/usr/bin/python3" : "python3", args, { stdio: ["pipe", "ignore", "ignore"] })
          p.on("error", () => resolve(null))
          p.on("close", (code) => resolve(code === 0 && existsSync(out) ? out : null))
          p.stdin.end(text)
        } catch { resolve(null) }
      })
    }
    async function tgVoice(topic: number, bytes: Uint8Array): Promise<boolean> {
      const t = token()
      if (!t) return false
      const fd = new FormData()
      fd.append("chat_id", String(config().chat_id))
      fd.append("message_thread_id", String(topic))
      fd.append("voice", new Blob([bytes], { type: "audio/ogg" }), "voice.ogg")
      try {
        const r = await fetch(`https://api.telegram.org/bot${t}/sendVoice`, {
          method: "POST", body: fd, signal: AbortSignal.timeout(60000),
        })
        const j: Any = await r.json()
        if (!j.ok) console.error(`[tgcode] sendVoice: ${j.description}`)
        return !!j.ok
      } catch (e) {
        console.error(`[tgcode] sendVoice: ${e}`)
        return false
      }
    }
    async function voiceReply(sid: string, text: string) {
      const topic = load(TOPICS, {})[sid]
      if (!topic?.topic || !topic.voice) return
      const file = await speak(text)
      if (!file) return
      const bytes = new Uint8Array(readFileSync(file))
      try { unlinkSync(file) } catch { /* tmp */ }
      await tgVoice(topic.topic, bytes)
    }

    const controller = new AbortController()
    // Плагин загружается в каждом проекте (location) отдельным экземпляром, а поток
    // событий общий. Зеркалит только экземпляр проекта самой сессии — иначе ответ
    // уходит в топик по числу загруженных проектов (19.12: пять копий подряд).
    const here = ctx.location?.directory
    // Очередь неотправленного — свой файл у экземпляра каждого проекта: плагин
    // загружается в нескольких проектах, и общую очередь они отправили бы по
    // несколько раз.
    let h = 5381
    for (const ch of String(here ?? "")) h = ((h << 5) + h + ch.charCodeAt(0)) | 0
    const OUTBOX_LOC = `${DIR}/outbox-${(h >>> 0).toString(16)}.json`
    const verdict = new Map<string, { child: boolean; recheck: number }>()   // решение «дочерняя?» по сессии
    // какой промпт хозяина уже показан в топике («💬»): sid → id последнего показанного сообщения
    const ECHOED_LOC = `${DIR}/echoed-${(h >>> 0).toString(16)}.json`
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
    // forceTopic — куда писать сессии без топика (дочерней): иначе её запрос висел бы без ответа.
    async function askPermission(ev: Any, sid: string, title: string, forceTopic?: number) {
      const rid = ev.data?.id ?? ev.data?.requestID ?? ev.data?.request?.id
      if (!rid) return
      let req: Any = ev.data?.request
      if (!req?.action) {
        try { req = await ctx.permission.get({ sessionID: sid, requestID: rid }) } catch { req = null }
      }
      if (!req) return
      const topic = forceTopic ?? await topicFor(sid, title)
      if (!topic) return
      const key = Date.now().toString(36) + Math.random().toString(36).slice(2, 6)
      const perms = load(PERMS, {})
      perms[key] = { sid, rid, topic, ts: Date.now() }
      for (const k of Object.keys(perms)) if (Date.now() - perms[k].ts > 86400000) delete perms[k]
      save(PERMS, perms)
      const res = (req.resources ?? []).slice(0, 6).map((r: string) => esc(r.length > 300 ? r.slice(0, 300) + "…" : r))
      const text = `⚠️ <b>Жду разрешения</b>\n<code>${esc(String(req.action ?? ""))}</code>`
        + (forceTopic ? `\nДочерняя сессия (без топика): <code>${esc(String(title ?? "").slice(0, 80))}</code>` : "")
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
          if (await isChild(sid, info)) {               // дочерние сессии (порождены сессиями) — тоже
            if (ev.type === "permission.asked" && config().child_permissions !== false) await askPermission(ev, sid, info.title, 1)
            continue
          }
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
            // «💬» показываем на каждый НОВЫЙ промпт хозяина — все его сообщения после последнего показанного.
            // Источник — контекст сессии; после сжатия старых сообщений в нём нет, поэтому отметка хранит и время:
            // id ещё в контексте → берём сообщения после него; id исчез (сжатие) → берём созданные позже отметки.
            // 27.12: отметка по одному id после сжатия терялась, а запасной путь смотрел только на последнее
            // сообщение контекста (это уже ответ ассистента) — промпты из десктопа перестали отражаться во всех
            // больших сессиях. Мост присылает и по несколько промптов подряд — отражаем каждое.
            // Не отражаем: реплику из топика (демон ставит метку в injected.json ДО отправки в сессию), пересланное
            // старым шлюзом (tg_gateway.py: «НОВОЕ В Telegram [чат] от Имя: текст») и промпты сторожей с тегом «[ … ]».
            const msgs = await ctx.session.context({ sessionID: sid })
            const created = (m: Any): number => Number(m?.time?.created ?? 0)
            const isUser = (m: Any): boolean => m?.type === "user" && String(m.text ?? "").trim() !== ""
            const echoed = load(ECHOED_LOC, {})
            const mark = echoed[sid]                                   // {id, ts}; в старом формате — строка с id
            const pid = typeof mark === "string" ? mark : mark?.id
            const pts = mark && typeof mark === "object" ? Number(mark.ts ?? 0) : 0
            const seenAt = msgs.findIndex((m: Any) => m.id && m.id === pid)
            let cand: Any[]
            if (seenAt >= 0) cand = msgs.slice(seenAt + 1)
            else if (pts > 0) cand = msgs.filter((m: Any) => created(m) > pts)
            else cand = [...msgs].reverse().filter(isUser).slice(0, 1).filter((m: Any) => Date.now() - created(m) < 300000)
            const fresh = cand.filter(isUser)
            const inj = load(INJECTED, {})
            for (const m of fresh) {
              const text = String(m.text ?? "").trim()
              const note = (what: string) => trace(`${sid.slice(-8)} ${what} ${String(m.id).slice(-6)} «${text.slice(0, 60)}»`)
              if (/^(НОВОЕ В Telegram \[|\[[^\]\n]{2,40}\])/.test(text)) { note("пропуск: служебное или шлюз"); continue }
              const list: Any[] = Array.isArray(inj[sid]) ? inj[sid] : inj[sid] ? [inj[sid]] : []
              const k = list.findIndex((x: Any) => String(x?.text ?? "").trim() === text
                && Date.now() - x.ts < 1800000 && created(m) >= x.ts - 2000)
              if (k >= 0) {                                           // уже написано в ТГ: метка израсходована
                list.splice(k, 1)
                inj[sid] = list
                save(INJECTED, inj)
                note("пропуск: пришло из топика")
                continue
              }
              // метка хозяина (owner_label в config.json) — по ней видно, чья это реплика
              const topic = await topicFor(sid, info.title)
              const ok = topic ? await post(topic,
                `💬 <b>${esc(String(config().owner_label || "You"))}</b>\n<blockquote expandable>${esc(text.slice(0, 3500))}</blockquote>`,
                { parse_mode: "HTML" }) : false
              note(ok ? "показано в топике" : topic ? "НЕ ОТПРАВЛЕНО в Telegram" : "пропуск: у сессии нет топика")
            }
            const shown = fresh.length ? fresh[fresh.length - 1] : null
            if (shown && pid !== shown.id) {
              echoed[sid] = { id: shown.id, ts: created(shown) || Date.now() }
              save(ECHOED_LOC, echoed)
            }
          }
        } catch (e) {
          console.error("[tgcode]", e)
        }
      }
    })()

    // Очередь: то, что не ушло в Telegram (сеть пропала в момент ответа), повторяем
    // каждые 20 секунд и держим сутки. Отправка идёт строго по порядку.
    let flushing = false
    const timer = setInterval(async () => {
      if (flushing) return
      flushing = true
      try {
        const box = load(OUTBOX_LOC, [])
        if (!box.length) return
        const delivered = new Set<number>()
        for (const item of box) {
          if (Date.now() - item.ts > 86400000) { delivered.add(item.ts); continue }   // старше суток
          if (!(await deliver(item))) break                                          // ждём сеть, порядок не ломаем
          delivered.add(item.ts)
        }
        // перечитываем: за время отправки могли добавиться новые ответы
        save(OUTBOX_LOC, load(OUTBOX_LOC, []).filter((x: Any) => !delivered.has(x.ts)))
      } catch (e) {
        console.error("[tgcode] outbox", e)
      } finally {
        flushing = false
      }
    }, 20000)

    return () => { controller.abort(); clearInterval(timer) }
  },
}
