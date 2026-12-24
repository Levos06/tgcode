// Markdown → Telegram HTML (+ формулы картинками). Возвращает последовательность частей:
//   { type: "text", html, raw }            — sendMessage (parse_mode: HTML); raw — запасной
//   { type: "formula", latex, fallback }   — рендер в PNG и sendPhoto; fallback — если не выйдет
// Куски текста собираются по блокам, чтобы разрез не попадал внутрь кода.
// Ограничения Telegram: текст ≤ 4096 знаков, блок <pre> ≤ ~1000 знаков.

const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")

const INLINE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\[[^\]\n]+\]\((https?:\/\/[^)\s]+)\))|(\*[^*\n]+\*)/g

// ── LaTeX → Юникод (для простых формул) ─────────────────────────────────────────
const SUP = { "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴", "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹", "+": "⁺", "-": "⁻", "=": "⁼", "(": "⁽", ")": "⁾", n: "ⁿ", i: "ⁱ", a: "ᵃ", b: "ᵇ", c: "ᶜ", d: "ᵈ", e: "ᵉ", f: "ᶠ", g: "ᵍ", h: "ʰ", j: "ʲ", k: "ᵏ", l: "ˡ", m: "ᵐ", o: "ᵒ", p: "ᵖ", r: "ʳ", s: "ˢ", t: "ᵗ", u: "ᵘ", v: "ᵛ", w: "ʷ", x: "ˣ", y: "ʸ", z: "ᶻ", T: "ᵀ", "*": "*", "'": "′" }
const SUB = { "0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄", "5": "₅", "6": "₆", "7": "₇", "8": "₈", "9": "₉", "+": "₊", "-": "₋", "=": "₌", "(": "₍", ")": "₎", a: "ₐ", e: "ₑ", h: "ₕ", i: "ᵢ", j: "ⱼ", k: "ₖ", l: "ₗ", m: "ₘ", n: "ₙ", o: "ₒ", p: "ₚ", r: "ᵣ", s: "ₛ", t: "ₜ", u: "ᵤ", v: "ᵥ", x: "ₓ" }
const SYM = {
  alpha: "α", beta: "β", gamma: "γ", delta: "δ", epsilon: "ϵ", varepsilon: "ε", zeta: "ζ", eta: "η", theta: "θ", vartheta: "ϑ", iota: "ι", kappa: "κ", lambda: "λ", mu: "μ", nu: "ν", xi: "ξ", pi: "π", varpi: "ϖ", rho: "ρ", varrho: "ϱ", sigma: "σ", varsigma: "ς", tau: "τ", upsilon: "υ", phi: "ϕ", varphi: "φ", chi: "χ", psi: "ψ", omega: "ω", Gamma: "Γ", Delta: "Δ", Theta: "Θ", Lambda: "Λ", Xi: "Ξ", Pi: "Π", Sigma: "Σ", Upsilon: "Υ", Phi: "Φ", Psi: "Ψ", Omega: "Ω",
  ell: "ℓ", hbar: "ℏ", nabla: "∇", partial: "∂", infty: "∞", pm: "±", mp: "∓", times: "×", cdot: "·", div: "÷", approx: "≈", equiv: "≡", propto: "∝", le: "≤", leq: "≤", ge: "≥", geq: "≥", ne: "≠", neq: "≠", ll: "≪", gg: "≫", sim: "∼", simeq: "≃", cong: "≅", asymp: "≍", to: "→", rightarrow: "→", leftarrow: "←", Rightarrow: "⇒", Leftarrow: "⇐", leftrightarrow: "↔", mapsto: "↦", in: "∈", notin: "∉", ni: "∋", subset: "⊂", supset: "⊃", subseteq: "⊆", supseteq: "⊇", cup: "∪", cap: "∩", setminus: "∖", emptyset: "∅", varnothing: "∅", forall: "∀", exists: "∃", neg: "¬", wedge: "∧", vee: "∨", oplus: "⊕", otimes: "⊗", odot: "⊙", ldotp: "⋅", langle: "⟨", rangle: "⟩", ldots: "…", cdots: "⋯", vdots: "⋮", ddots: "⋱", prime: "′", circ: "∘", bullet: "•", star: "⋆", perp: "⊥", parallel: "∥", angle: "∠", degree: "°", square: "□", blacksquare: "■", dag: "†", dagger: "†", cal: "",  // cal handled below
  mathbb: "𝔹", mathcal: "𝒞", mathbf: "", mathrm: "", mathit: "", boldsymbol: "", operatorname: "", text: "", textrm: "", mathsf: "", mathtt: "", frak: "", mathfrak: "",
  sqrt: "√", sum: "Σ", prod: "Π", int: "∫", iint: "∬", iiint: "∭", oint: "∮", lim: "lim", sup: "sup", inf: "inf", max: "max", min: "min", arg: "arg", log: "log", ln: "ln", lg: "lg", exp: "exp", sin: "sin", cos: "cos", tan: "tan", sinh: "sh", cosh: "ch", tanh: "th", arctan: "arctan", arcsin: "arcsin", det: "det", dim: "dim", deg: "deg", gcd: "gcd", Pr: "Pr",
}
const BB = { R: "ℝ", N: "ℕ", Z: "ℤ", Q: "ℚ", C: "ℂ", E: "𝔼", P: "ℙ", "1": "𝟙", "0": "𝟘", H: "ℍ", V: "𝕍", S: "𝕊", D: "𝔻", F: "𝔽", X: "𝕏", U: "𝕍", A: "𝔸", B: "𝔹", L: "𝕃", O: "𝕆", G: "𝔾", K: "𝕂", M: "𝕄", T: "𝕋", W: "𝕎", Y: "𝕐" }
const CAL = { L: "ℒ", A: "𝒜", B: "ℬ", D: "𝒟", F: "ℱ", H: "ℋ", N: "𝒩", O: "𝒪", P: "𝒫", R: "ℛ", S: "𝒮", T: "𝒯", L2: "ℒ", X: "𝒳", M: "ℳ", C: "𝒞" }

const HARD = /\\(frac|dfrac|tfrac|sqrt|sum|prod|int|iint|iiint|oint|lim|sup|inf|max|min|overset|underset|stackrel|atop|binom|begin|end|substack|operatorname|lVert|rVert|lVert|lvert|rvert|lceil|rceil|lfloor|rfloor|lVert|Vert|hat|bar|tilde|vec|widehat|overline|underbrace|overbrace|mathop|mathrm|text|displaystyle|boxed)/
// формула «сложная», если в ней есть конструкции, которые в Юникоде выглядят плохо
const NEEDS_IMAGE = /\\(frac|dfrac|tfrac|sqrt|sum|prod|int|iint|iiint|oint|lim|overset|underset|stackrel|atop|binom|begin|substack|operatorname|overline|underbrace|overbrace|boxed|lVert|rVert|lvert|rvert|lceil|rceil|lfloor|rfloor|langle|rangle)|\\(max|min|sup|inf|log|ln|exp|Pr|arg|det)_/

function group(str, i) {
  // str[i] === "{": вернуть [содержимое, индекс после закрывающей скобки]
  let depth = 0
  for (let j = i; j < str.length; j++) {
    if (str[j] === "{") depth++
    else if (str[j] === "}") { depth--; if (!depth) return [str.slice(i + 1, j), j + 1] }
  }
  return [str.slice(i + 1), str.length]
}
function arg(str, i) {
  // аргумент команды: {..} или один символ (пропуская пробелы)
  while (str[i] === " ") i++
  if (str[i] === "{") return group(str, i)
  if (str[i] === "\\") { const m = /^\\[a-zA-Z]+/.exec(str.slice(i)); return [str.slice(i, i + (m ? m[0].length : 2)), i + (m ? m[0].length : 2)] }
  return [str[i] || "", i + 1]
}
const script = (s, map) => [...s].map((ch) => map[ch] ?? ch).join("")

export function texToUnicode(tex) {
  let s = tex.replace(/\\displaystyle|\\limits|\\nolimits|\\left|\\right/g, " ")
    .replace(/\\[,!;:]/g, " ").replace(/\\ /g, " ").replace(/~/g, " ").replace(/\s+/g, " ").trim()
  s = s.replace(/\\(mathbb|mathcal|mathbf|mathrm|mathit|boldsymbol|mathsf|mathtt|mathfrak|text|textrm|operatorname)\{([^{}]*)\}/g, (m, cmd, body) => {
    if (cmd === "mathbb") return [...body].map((c) => BB[c] ?? c).join("")
    if (cmd === "mathcal") return [...body].map((c) => CAL[c] ?? c).join("")
    return body
  })
  // hats/bars
  s = s.replace(/\\(hat|bar|tilde|vec|widehat|overline)\{([a-zA-Z0-9]+)\}/g, (m, cmd, x) => {
    const mark = cmd === "hat" || cmd === "widehat" ? "\u0302" : cmd === "bar" || cmd === "overline" ? "\u0304" : cmd === "tilde" ? "\u0303" : "\u20d7"
    return [...x].join("") + mark
  })
  s = s.replace(/\\frac\{([^{}]*)\}\{([^{}]*)\}/g, (m, a, b) => `${/[+\- ]/.test(a) ? `(${a})` : a}/${/[+\- ]/.test(b) ? `(${b})` : b}`)
  s = s.replace(/\\binom\{([^{}]*)\}\{([^{}]*)\}/g, "C($1,$2)")
  s = s.replace(/\\sqrt\{([^{}]*)\}/g, "√($1)")
  let out = ""
  let i = 0
  while (i < s.length) {
    const ch = s[i]
    if (ch === "^" || ch === "_") {
      const [a, j] = arg(s, i + 1)
      out += script(texToUnicode(a), ch === "^" ? SUP : SUB)
      i = j
    } else if (ch === "\\") {
      const m = /^\\([a-zA-Z]+)/.exec(s.slice(i))
      if (m) {
        out += SYM[m[1]] ?? m[1]
        i += m[0].length
        if (m[1] === "sqrt") { const [a, j] = arg(s, i); out += `(${texToUnicode(a)})`; i = j }
      } else { out += s[i + 1] ?? ""; i += 2 }
    } else if (ch === "{" || ch === "}") i++
    else { out += ch; i++ }
  }
  return out.replace(/\s+/g, " ").trim()
}

// ── маркдаун-инлайн ─────────────────────────────────────────────────────────────
function inline(s) {
  // формулы → Юникод; подставляем после экранирования, через защищённые метки.
  // $$…$$ внутри абзаца — тоже в Юникод (многострочные $$ обрабатываются блоком выше).
  const math = []
  const stash = (f) => { math.push(esc(texToUnicode(f))); return `\u0000${math.length - 1}\u0000` }
  s = s.replace(/\$\$([^\$\n]+?)\$\$/g, (m, f) => stash(f))
  // $…$: после открывающего $ не цифра и перед ним не буква/цифра (чтобы не трогать «$5 и $10»)
  s = s.replace(/(?<![\$\\\w])\$(?!\d)([^\$\n]+?)\$(?![\d])/g, (m, f) => stash(f))
  let out = esc(s).replace(INLINE, (m, code, bold, link, url, ital) => {
    if (code) return `<code>${code.slice(1, -1)}</code>`
    if (bold) return `<b>${bold.slice(2, -2)}</b>`
    if (link) return `<a href="${url}">${link.slice(1, link.lastIndexOf("]("))}</a>`
    return `<i>${ital.slice(1, -1)}</i>`
  })
  return out.replace(/\u0000(\d+)\u0000/g, (m, k) => math[+k])
}

const stripMd = (s) => s.replace(/\*\*|__|`/g, "").replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1$2").trim()

// ── доллары в нативном rich-сообщении ──────────────────────────────────────────
// Telegram разбирает любую пару $…$ в абзаце как формулу, даже «~$4,55, остаток $6,72»
// (20.12: в топике получилось «4,55, остаток6, 72»). Формулой считаем только то же,
// что и в запасном пути inline(): открывающий $ не после буквы/цифры и не перед цифрой,
// закрывающий не перед цифрой, либо $$…$$. Остальные $ экранируем: Telegram показывает
// \$ как обычный знак. Код (строки и блоки) не трогаем.
export function protectDollars(md) {
  const isMathOrDollar = /(\$\$[\s\S]+?\$\$)|((?<![\$\\\w])\$(?!\d)[^$\n]+?\$(?!\d))|\$/g
  const fix = (s) => s.replace(isMathOrDollar, (m) => (m === "$" ? "\\$" : m))
  return md.split(/(```[\s\S]*?(?:```|$)|`[^`\n]+`)/g).map((p, i) => (i % 2 ? p : fix(p))).join("")
}

// ── таблицы в нативном rich-сообщении ──────────────────────────────────────────
// Telegram собирает таблицу в блок только после пустой строки. Если модель написала
// таблицу сразу за абзацем, строки прилипают к нему сплошным текстом («| группа | роль |»
// в одну строку — 24.12), а после пункта списка таблица вовсе прячется внутрь пункта.
// Перед строкой-заголовком таблицы без пустой строки ставим её. Код и цитаты не трогаем.
const isDelim = (s) => {
  const t = s.trim()
  if (!/\|/.test(t) || !/-{3,}/.test(t) || /[^|:\-\s]/.test(t)) return false
  if (/^\|/.test(t) && /\|$/.test(t)) return true              // |---|---|  или  |---|
  return /^:?-+:?\s*(\|\s*:?-+:?\s*)+$/.test(t)               // --- | --- | ---
}
const isRow = (s) => /^\s*\|.*\|\s*$/.test(s) || /^\s*[^|\n]+\s*\|\s*[^|\n]+\|/.test(s)

export function fixTables(md) {
  const lines = md.replace(/\r/g, "").split("\n")
  const out = []
  let fence = false
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    if (/^\s*```/.test(line)) fence = !fence
    const header = !fence && i + 1 < lines.length && line.includes("|") && !isDelim(line) && isDelim(lines[i + 1])
    if (header) {
      const prev = out[out.length - 1]
      if (prev !== undefined && prev.trim() !== "" && !isRow(prev) && !/^\s*>/.test(prev)) out.push("")
    }
    out.push(line)
  }
  return out.join("\n")
}

// ── таблица: колонки выравниваются по ширине, моноширинным блоком ───────────────
function tableHtml(rows) {
  const grid = rows
    .filter((r) => !/^\s*\|?\s*:?-{2,}/.test(r))
    .map((r) => r.replace(/^\s*\|/, "").replace(/\|\s*$/, "").split("|").map((c) => stripMd(c)))
  const cols = Math.max(...grid.map((r) => r.length))
  const w = Array.from({ length: cols }, (_, c) => Math.max(1, ...grid.map((r) => [...(r[c] ?? "")].length)))
  const line = (r) => "| " + r.concat(Array(cols - r.length).fill("")).map((c, i) => c + " ".repeat(w[i] - [...c].length)).join(" | ") + " |"
  const sep = "+" + w.map((x) => "-".repeat(x + 2)).join("+") + "+"
  return `<pre><code>${esc([line(grid[0]), sep, ...grid.slice(1).map(line)].join("\n"))}</code></pre>`
}

// режет текст на части ≤ limit, по строкам или по словам
function chop(text, limit) {
  const out = []
  let rest = text
  while (rest.length > limit) {
    const win = rest.slice(0, limit)
    let cut = Math.max(win.lastIndexOf("\n"), win.lastIndexOf(" "))
    if (cut < limit * 0.5) cut = limit
    out.push(rest.slice(0, cut))
    rest = rest.slice(cut).replace(/^\s+/, "")
  }
  if (rest) out.push(rest)
  return out
}

export function mdToTg(markdown) {
  const lines = markdown.replace(/\r/g, "").split("\n")
  const items = []   // { type:"text", html, raw } | { type:"formula", latex, fallback }
  let html = "", raw = ""
  const flush = () => { if (html.trim()) items.push({ type: "text", html, raw }); html = ""; raw = "" }
  const addText = (text) => { for (const p of chop(text, 2800)) { if (html.length + p.length > 3800) flush(); html += inline(p) + "\n\n"; raw += (raw ? "\n\n" : "") + p } }
  const addPre = (text) => { for (const p of chop(text, 900)) { if (html.length + p.length > 3800) flush(); html += `<pre>${esc(p)}</pre>`; raw += (raw ? "\n\n" : "") + p } }

  const addFormula = (latex) => {
    const clean = latex.replace(/\\displaystyle/g, "").replace(/\s+/g, " ").trim()
    flush()
    const fallback = `<pre><code>${esc(clean)}</code></pre>`
    if (!NEEDS_IMAGE.test(clean)) {
      html = `<code>${esc(texToUnicode(clean))}</code>`; raw = clean
      return
    }
    items.push({ type: "formula", latex: clean, fallback })
  }

  for (let i = 0; i < lines.length; ) {
    const line = lines[i]
    if (/^\s*$/.test(line)) { i++; continue }
    if (/^```/.test(line)) {
      let j = i + 1
      const body = []
      while (j < lines.length && !/^```/.test(lines[j])) body.push(lines[j++])
      if (j < lines.length) j++
      addPre(body.join("\n"))
      i = j
      continue
    }
    if (/^\s*\$\$/.test(line) || /^\\\[/.test(line)) {
      const open = /^\s*\$\$/.test(line) ? "$$" : "\\["
      const close = open === "$$" ? "$$" : "\\]"
      const buf = []
      let j = i
      let rest = line.replace(open === "$$" ? /^\s*\$\$/ : /^\\\[/, "")
      let done = false
      if (rest.includes(close)) { buf.push(rest.slice(0, rest.indexOf(close))); done = true; j++ }
      else { if (rest.trim()) buf.push(rest); j++; while (j < lines.length && !lines[j].includes(close)) buf.push(lines[j++]); if (j < lines.length) { buf.push(lines[j].slice(0, lines[j].indexOf(close))); j++ } }
      addFormula(buf.join("\n"))
      i = done ? j : j
      continue
    }
    if (/^\s*\|/.test(line)) {
      let j = i
      const tbl = []
      while (j < lines.length && /^\s*\|/.test(lines[j])) tbl.push(lines[j++])
      if (html.length + 1200 > 3800) flush()
      html += tableHtml(tbl); raw += (raw ? "\n\n" : "") + tbl.join("\n")
      i = j
      continue
    }
    if (/^#{1,6}\s+/.test(line)) {
      const t = line.replace(/^#{1,6}\s+/, "")
      if (html.length + t.length > 3800) flush()
      html += `<b>${inline(t)}</b>\n`; raw += t + "\n"
      i++
      continue
    }
    if (/^>\s?/.test(line)) {
      let j = i
      const q = []
      while (j < lines.length && /^>\s?/.test(lines[j])) q.push(lines[j++].replace(/^>\s?/, ""))
      const t = q.join("\n")
      if (html.length + t.length > 3800) flush()
      html += `<blockquote>${inline(t)}</blockquote>`; raw += (raw ? "\n\n" : "") + t
      i = j
      continue
    }
    let j = i
    const p = []
    while (j < lines.length && !/^\s*$/.test(lines[j]) && !/^```|^\s*\||^\s*\$\$|^\\\[|^#{1,6}\s+|^>\s?/.test(lines[j])) p.push(lines[j++])
    addText(p.join("\n"))
    i = j
  }
  flush()
  return items
}
