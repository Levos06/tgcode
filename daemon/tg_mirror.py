#!/usr/bin/env python3
"""tgcode — зеркало OpenCode ↔ Telegram. Направление Telegram → OpenCode.

Сообщения владельца в топиках супергруппы уходят промптом в соответствующую сессию.
Топик = сессия. Соответствие лежит в <TGCODE_HOME>/topics.json (его пишет и плагин
plugin/index.ts, который шлёт ответы ассистента в топики).

Принимает: текст, фото и файлы (уходят вложениями), голосовые (расшифровка локальным
mlx-whisper, если он установлен). Обрабатывает кнопки разрешений
(perm|<once|always|reject>|<ключ>), которые плагин присылает, когда сессия ждёт разрешения.

Запуск — launchd-агент (install/install.sh) или просто `python3 tg_mirror.py`.

Секреты в коде не хранятся:
  токен бота      — env TGCODE_BOT_TOKEN или строка TG_TOKEN= в файле
                    $TGCODE_TOKEN_FILE, ~/.config/tgcode/bot.env
  пароль сервера  — env OPENCODE_PASSWORD или ~/.config/opencode/service.json
  адрес сервера   — env OPENCODE_SERVER (по умолчанию http://127.0.0.1:49374)

Команды в любом топике группы (только владелец):
  /new [название]   новая сессия + топик
  /list             последние сессии и их топики
  /topic <номер>    создать топик для сессии из списка /list
"""
import base64
import json
import os
import pathlib
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HOME = pathlib.Path.home()
STATE = pathlib.Path(os.environ.get("TGCODE_HOME", str(HOME / ".config/tgcode")))
INBOX = STATE / "inbox"
CFG, TOPICS, INJ, PERMS, OFFSET, SETUP = (
    STATE / f"{n}.json"
    for n in ("config", "topics", "injected", "permissions", "offset", "voice_setup")
)
# Маршруты клиентских чатов - УДАЛЕНЫ 18.12.2026: скоуп зеркала - только
# топики ↔ сессии. Клиентские и коллегиальные чаты доставляет push-хвост
# шлюза (tg_gateway.py + push.json), по решению Льва: «две программы,
# две разные функции».

LOG = STATE / "daemon.log"
SERVER = os.environ.get("OPENCODE_SERVER", "http://127.0.0.1:49374").rstrip("/")
TOKEN_FILES = [
    pathlib.Path(os.environ["TGCODE_TOKEN_FILE"]) if os.environ.get("TGCODE_TOKEN_FILE") else None,
    STATE / "bot.env",
]
WHISPER = {
    "python": os.environ.get("TGCODE_WHISPER_PYTHON", str(HOME / ".venvs/tgcode/bin/python")),
    "model": os.environ.get("TGCODE_WHISPER_MODEL", "mlx-community/whisper-large-v3-turbo"),
    "language": os.environ.get("TGCODE_WHISPER_LANGUAGE", "ru"),
}
# Расшифровка получше: Qwen3-ASR через mlx-audio. Whisper_large-v3-turbo на русском
# теряет пунктуацию (25.12: 9 голосовых из 32 приехали без единой запятой и заглавных),
# Qwen3-ASR ставит знаки всегда и умеет «горячие слова» — словарь хозяина.
QWEN_ASR = {
    "python": os.path.expanduser(os.environ.get("TGCODE_STT_PYTHON") or str(HOME / ".venvs/tgcode/bin/python")),
    "model": os.environ.get("TGCODE_STT_MODEL", "mlx-community/Qwen3-ASR-1.7B-8bit"),
}
_QWEN_OK = None
LABEL = {"once": "✅ разрешено (один раз)", "always": "✅ разрешено всегда", "reject": "⛔ отклонено"}
COMMANDS = [
    {"command": "new", "description": "New session + topic"},
    {"command": "list", "description": "Recent sessions"},
    {"command": "topic", "description": "Topic for a session from /list (/topic <n>)"},
    {"command": "voice", "description": "Read aloud: /voice <text>, /voice on|off, /voice setup"},
    {"command": "help", "description": "What the mirror can do"},
]
HELP = (
    "OpenCode ↔ Telegram mirror.\n"
    "Each topic is one session: your message goes to the session, the reply comes from the bot.\n"
    "Photos and files can be sent here too — they go as attachments. Voice notes are transcribed.\n\n"
    "/new [title] — new session with a topic\n"
    "/list — recent sessions\n"
    "/topic <n> — create a topic for a session from the list\n"
    "/voice <text> — read the text aloud as a voice note\n"
    "/voice (in reply to the bot) — read that message aloud\n"
    "/voice on | off — also send the replies in this topic as voice notes\n"
    "/voice setup — record 5–7 seconds of your voice to read in it\n"
    "/voice default — back to the standard synthetic voice"
)


def log(msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(line, flush=True)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


def load(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1))
    os.replace(tmp, path)


def bot_token():
    if os.environ.get("TGCODE_BOT_TOKEN"):
        return os.environ["TGCODE_BOT_TOKEN"]
    for path in TOKEN_FILES:
        if not path:
            continue
        try:
            for line in path.read_text().splitlines():
                if line.startswith("TG_TOKEN="):
                    return line.split("=", 1)[1].strip().strip("\"'")
        except OSError:
            continue
    return ""


LAST_ERROR = ""   # причина последней ошибки Bot API: "net: …" (сеть, повторить) или "api: …" (отказ Telegram)


# ── транспорт Telegram: домен ↔ прямой IP ───────────────────────────────────────
# 26.12: системный туннель (AmneziaVPN, fake-IP 198.18.x.x) резал соединение с api.telegram.org
# по домену («EOF occurred in violation of protocol»), а по прямому IP Telegram отвечал за 0,2 с.
# После двух сбоев подряд демон подставляет прямой адрес только для этого домена — SNI и проверка
# сертификата остаются по домену; раз в полчаса пробует обычный путь снова. Плагин (другой процесс)
# узнаёт о режиме по файлу pin_telegram_ip и делает так же через curl --resolve.
TG_HOST = "api.telegram.org"
TG_IPS = [x.strip() for x in os.environ.get("TGCODE_TELEGRAM_IPS", "149.154.167.220,149.154.166.110").split(",") if x.strip()]
PIN = {"on": False, "ip": 0, "fails": 0, "probe_at": 0.0, "probing": False}
PIN_FLAG = STATE / "pin_telegram_ip"
_real_getaddrinfo = socket.getaddrinfo


def install_transport():
    def _getaddrinfo(host, *a, **kw):
        if PIN["on"] and isinstance(host, str) and host.lower() == TG_HOST and TG_IPS:
            host = TG_IPS[PIN["ip"] % len(TG_IPS)]
        return _real_getaddrinfo(host, *a, **kw)
    socket.getaddrinfo = _getaddrinfo


def tg_before():
    """Перед запросом к Telegram: пора ли пробовать обычный путь (раз в полчаса при прямом IP)."""
    if PIN["on"] and not PIN["probing"] and time.time() - PIN["probe_at"] > 1800:
        PIN["probing"] = True
        PIN["on"] = False


def tg_transport(ok):
    """После запроса к Telegram: два сбоя подряд → прямой IP; при прямом IP сбой → следующий адрес."""
    now = time.time()
    if PIN["probing"]:
        PIN["probing"], PIN["probe_at"] = False, now
        if ok:
            if PIN_FLAG.exists():
                PIN_FLAG.unlink()
            log("транспорт: Telegram снова доступен по домену — возвращаюсь к обычному пути")
        else:
            PIN["on"] = True
        return
    if not PIN["on"]:
        PIN["fails"] = 0 if ok else PIN["fails"] + 1
        if PIN["fails"] >= 2 and TG_IPS:
            PIN.update(on=True, ip=0, fails=0, probe_at=now)
            PIN_FLAG.write_text(json.dumps({"ip": TG_IPS[0], "since": now}))
            log(f"транспорт: Telegram недоступен по домену — перехожу на прямой IP {TG_IPS[0]}")
    elif not ok:
        PIN["ip"] += 1
        PIN["probe_at"] = now
        log(f"транспорт: прямой IP не ответил — пробую {TG_IPS[PIN['ip'] % len(TG_IPS)]}")


def tg(method, **params):
    """Bot API. Возвращает result или None; причина ошибки — в LAST_ERROR и в логе."""
    global LAST_ERROR
    token = bot_token()
    if not token:
        log("bot token not found (TGCODE_BOT_TOKEN or TG_TOKEN= in bot.env)")
        return None
    payload = {}
    for k, v in params.items():
        if v is None:
            continue
        payload[k] = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
    data = urllib.parse.urlencode(payload).encode()
    tg_before()
    try:
        with urllib.request.urlopen(
            "https://api.telegram.org/bot" + token + "/" + method, data=data, timeout=40
        ) as r:
            body = json.load(r)
        tg_transport(True)
    except urllib.error.HTTPError as e:
        tg_transport(True)          # сервер ответил — транспорт в порядке, ошибка на стороне API
        try:
            desc = json.load(e).get("description", "")
        except ValueError:
            desc = e.read(200).decode(errors="replace")
        LAST_ERROR = "api: " + desc
        log(f"tg {method}: {desc}")
        return None
    except (urllib.error.URLError, ValueError, OSError) as e:
        tg_transport(isinstance(e, ValueError))   # ответ пришёл, но не JSON — транспорт тоже в порядке
        LAST_ERROR = "net: " + str(e)
        log(f"tg {method}: {e}")
        return None
    if not body.get("ok"):
        LAST_ERROR = "api: " + str(body.get("description"))
        log(f"tg {method}: {body.get('description')}")
        return None
    LAST_ERROR = ""
    return body.get("result")


def esc(s):
    """message.text приходит простым текстом — перед отправкой как HTML экранируем."""
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ── OpenCode server ────────────────────────────────────────────────────────────
def oc_password():
    if os.environ.get("OPENCODE_PASSWORD"):
        return os.environ["OPENCODE_PASSWORD"]
    try:
        return json.loads((HOME / ".config/opencode/service.json").read_text()).get("password", "")
    except (OSError, ValueError):
        return ""


def oc(method, path, body=None, query=None):
    """API локального сервера OpenCode (Basic auth)."""
    url = SERVER + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Basic " + base64.b64encode(f"opencode:{oc_password()}".encode()).decode())
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=30) as r:
        out = json.load(r)
    return out.get("data", out)


def session_by_topic(thread_id):
    for sid, info in load(TOPICS, {}).items():
        if info.get("topic") == thread_id:
            return sid
    return None


def recent_sessions(limit=15):
    return oc("GET", "/api/session", query={"location[directory]": str(HOME), "limit": limit}) or []


def make_topic(sid, title):
    """Создать топик для сессии, если его ещё нет. Возвращает message_thread_id или None."""
    topics = load(TOPICS, {})
    if topics.get(sid, {}).get("topic"):
        return topics[sid]["topic"]
    name = " ".join((title or "Untitled").split())[:120]
    res = tg("createForumTopic", chat_id=load(CFG, {}).get("chat_id"), name=name)
    if not res or "message_thread_id" not in res:
        return None
    topics[sid] = {"topic": res["message_thread_id"], "title": name}
    save(TOPICS, topics)
    return res["message_thread_id"]


def reply(chat_id, thread_id, text):
    tg("sendMessage", chat_id=chat_id, message_thread_id=thread_id, text=text,
       disable_web_page_preview=True)


# ── доставка в сессию ──────────────────────────────────────────────────────────
seen_ok = True    # реакция «прочитано» разрешена (выключается только при отказе Telegram по правам)
seen_off_at = 0   # когда выключили — чтобы через 10 минут попробовать снова


def mark_seen(chat_id, message_id):
    """Реакция 👀 на сообщение владельца — видно, что дошло, ещё до ответа.
    Выключается только при настоящей нехватке прав и не навсегда: через 10 минут пробует снова.
    Сетевой сбой и «message to react not found» (удалённое или чужое сообщение) — не повод выключать:
    27.12 21:18 одна такая ошибка сняла 👀 со всех последующих сообщений, включая голосовые."""
    global seen_ok, seen_off_at
    if not seen_ok:
        if time.time() - seen_off_at < 600:
            return
        seen_ok = True
        log("реакция «прочитано» снова включена (прошло 10 минут)")
    if tg("setMessageReaction", chat_id=chat_id, message_id=message_id,
          reaction=[{"type": "emoji", "emoji": "👀"}]) is None and LAST_ERROR.startswith("api:") \
            and re.search(r"rights|forbidden|REACTION|CHAT_", LAST_ERROR, re.I):
        seen_ok, seen_off_at = False, time.time()
        log(f"реакция «прочитано» отключена на 10 минут: {LAST_ERROR}")


def send_prompt(sid, text, files=None):
    """Промпт в сессию. Метка ставится ДО отправки: событие о доставке приходит
    раньше, чем вернётся HTTP-ответ, и плагин не должен эхом повторить реплику."""
    inj = load(INJ, {})
    cur = inj.get(sid)
    lst = cur if isinstance(cur, list) else ([cur] if cur else [])
    # меток может быть несколько: Лев пишет подряд два сообщения, сессия занята — обе ждут доставки
    now = int(time.time() * 1000)
    lst = [x for x in lst if now - x.get("ts", 0) < 1800000][-19:]
    lst.append({"text": text, "ts": now})
    inj[sid] = lst
    save(INJ, inj)
    body = {"text": text}
    if files:
        body["files"] = files
    oc("POST", f"/api/session/{sid}/prompt", body=body)
    log(f"prompt → {sid} ({len(text)} chars{', files: ' + str(len(files)) if files else ''})")


# ── исходящие голосовые (синтез речи) ────────────────────────────────────────
def tts_settings():
    st = load(CFG, {}).get("tts") or {}
    return {k: (os.path.expanduser(v) if isinstance(v, str) else v) for k, v in st.items()}


def ffmpeg_bin():
    return tts_settings().get("ffmpeg") or shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"


def speak(text):
    """Текст → OGG/Opus для голосового сообщения. Возвращает путь или None.
    Без личного референса читает стандартный синтетический голос из репозитория."""
    st = tts_settings()
    script = pathlib.Path(__file__).resolve().parent.parent / "tts" / "tts.py"
    out_dir = STATE / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"voice-{int(time.time() * 1000)}.ogg"
    cmd = [sys.executable, str(script), "--out", str(out), "--engine", st.get("engine", "auto"),
           "--ffmpeg", ffmpeg_bin()]
    for key, flag in (("python", "--python"), ("ref", "--ref"), ("ref_text", "--ref-text"),
                      ("model", "--model"), ("voice", "--voice")):
        if st.get(key):
            cmd += [flag, str(st[key])]
    try:
        r = subprocess.run(cmd, input=text, capture_output=True, text=True, timeout=600)
    except (subprocess.SubprocessError, OSError) as e:
        log(f"tts: {e}")
        return None
    if r.returncode != 0 or not out.exists():
        log(f"tts не справился: {(r.stderr or r.stdout).strip()[-300:]}")
        return None
    return out


def has_personal_voice():
    return bool(tts_settings().get("ref"))


def voice_hint():
    """Один раз говорим, что голос синтетический, и как записать свой."""
    cfg = load(CFG, {})
    if has_personal_voice() or cfg.get("voice_hint_shown"):
        return ""
    cfg["voice_hint_shown"] = True
    save(CFG, cfg)
    return "\n\nℹ️ Это стандартный синтетический голос. Если хотите живой — своим голосом: " \
           "наберите /voice setup и запишите 5–7 секунд речи."


def adopt_voice(src, user_id):
    """Голосовое 3–20 с → референс для клона: wav + расшифровка.
    Возвращает (wav, text) или (None, причина)."""
    try:
        probe = subprocess.run(
            [ffmpeg_bin().replace("ffmpeg", "ffprobe"), "-v", "error", "-show_entries",
             "format=duration", "-of", "csv=p=0", str(src)],
            capture_output=True, text=True, timeout=30,
        )
        dur = float(probe.stdout.strip() or 0)
    except (subprocess.SubprocessError, OSError, ValueError):
        dur = 0.0
    if dur and dur < 3:
        return None, "Слишком короткая запись — нужно 5–7 секунд речи."
    voices = STATE / "voices"
    voices.mkdir(parents=True, exist_ok=True)
    wav = voices / f"{user_id}.wav"
    try:
        subprocess.run(
            [ffmpeg_bin(), "-y", "-loglevel", "error", "-i", str(src), "-t", "20",
             "-ar", "22050", "-ac", "1", "-c:a", "pcm_s16le", str(wav)],
            check=True, timeout=120,
        )
    except subprocess.SubprocessError as e:
        log(f"voice setup: {e}")
        return None, "Не удалось обработать запись."
    text = transcribe(wav)
    if not text or len(text) < 8:
        return None, "Не расслышал речь в записи — запишите ещё раз, чуть громче."
    return wav, text


def set_personal_voice(user_id, wav, text):
    cfg = load(CFG, {})
    tts = dict(cfg.get("tts") or {})
    tts.pop("voice", None)
    tts["ref"] = str(wav)
    tts["ref_text"] = text
    cfg["tts"] = tts
    save(CFG, cfg)


def clear_personal_voice():
    cfg = load(CFG, {})
    tts = dict(cfg.get("tts") or {})
    tts.pop("ref", None)
    tts.pop("ref_text", None)
    cfg["tts"] = tts
    save(CFG, cfg)


def handle_voice_reference(chat, thread, msg):
    """Голосовое, присланное после /voice setup, — не промпт, а образец голоса."""
    user_id = (msg.get("from") or {}).get("id")
    setup = load(SETUP, {})
    setup.pop(str(user_id), None)
    save(SETUP, setup)
    tg("sendChatAction", chat_id=chat["id"], message_thread_id=thread, action="record_voice")
    src = download(msg["voice"]["file_id"], "reference.ogg")
    if not src:
        return reply(chat["id"], thread, "Не получилось скачать запись — попробуйте ещё раз.")
    wav, text = adopt_voice(src, user_id)
    try:
        src.unlink()
    except OSError:
        pass
    if not wav:
        return reply(chat["id"], thread, text)
    set_personal_voice(user_id, wav, text)
    log(f"personal voice set for {user_id} ({len(text)} chars of reference text)")
    reply(chat["id"], thread, "Готово — теперь читаю вашим голосом. Так это звучит:")
    path = speak("Привет. Теперь я говорю вашим голосом. Стандартный синтетический голос можно вернуть командой voice default.")
    if path:
        send_voice(chat["id"], thread, path)


def send_voice(chat_id, thread_id, path):
    """sendVoice (multipart): файл уходит как голосовое сообщение."""
    token = bot_token()
    if not token:
        return None
    boundary = "----tgcode" + os.urandom(12).hex()
    parts = []
    for name, value in (("chat_id", chat_id), ("message_thread_id", thread_id)):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="voice"; filename="voice.ogg"\r\n'
        f"Content-Type: audio/ogg\r\n\r\n".encode() + path.read_bytes() + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(
        "https://api.telegram.org/bot" + token + "/sendVoice", data=b"".join(parts), method="POST"
    )
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            body = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            desc = json.load(e).get("description", "")
        except ValueError:
            desc = e.read(200).decode(errors="replace")
        log(f"tg sendVoice: {desc}")
        return None
    except (urllib.error.URLError, ValueError, OSError) as e:
        log(f"tg sendVoice: {e}")
        return None
    if not body.get("ok"):
        log(f"tg sendVoice: {body.get('description')}")
        return None
    try:
        path.unlink()
    except OSError:
        pass
    return body.get("result")


def set_voice(sid, on):
    topics = load(TOPICS, {})
    topics.setdefault(sid, {})["voice"] = on
    save(TOPICS, topics)


def cmd_voice(chat_id, thread_id, arg, msg, user_id):
    """/voice <текст> | /voice в ответ на сообщение бота | /voice on|off | /voice setup | /voice default."""
    arg = (arg or "").strip()
    sid = session_by_topic(thread_id)
    low = arg.lower()
    if low in ("setup", "настроить", "записать", "мой голос"):
        setup = load(SETUP, {})
        setup[str(user_id)] = {"ts": int(time.time()), "chat": chat_id, "thread": thread_id}
        save(SETUP, setup)
        return reply(chat_id, thread_id,
                     "Запишите голосовое на 5–7 секунд — любую фразу спокойным голосом, без шума — "
                     "и пришлите сюда. Я расшифрую его и буду читать вашим голосом.\n"
                     "Передумали — просто не присылайте ничего (запрос сгорит через 15 минут).")
    if low in ("default", "стандарт", "сброс"):
        clear_personal_voice()
        reply(chat_id, thread_id, "Вернул стандартный синтетический голос. Так он звучит:")
        path = speak("Это стандартный голос ассистента. Синтетический и нейтральный.")
        if path:
            send_voice(chat_id, thread_id, path)
        return
    if low in ("on", "вкл", "1", "off", "выкл", "0"):
        if not sid:
            return reply(chat_id, thread_id, "This topic is not linked to a session — /list and /topic <n> first.")
        on = low in ("on", "вкл", "1")
        set_voice(sid, on)
        text = ("🔊 Голосовые ответы включены для этого топика." if on
                else "Голосовые ответы выключены — только текст.")
        return reply(chat_id, thread_id, text + (voice_hint() if on else ""))
    text = arg
    if not text:
        r = msg.get("reply_to_message") or {}
        if not (r.get("from") or {}).get("is_bot"):
            return reply(chat_id, thread_id,
                         "Формат: /voice <текст>, /voice в ответ на сообщение бота, /voice on|off, "
                         "/voice setup — записать свой голос.")
        rich = r.get("rich_message") or {}
        text = (r.get("text") or rich.get("text") or r.get("caption") or "").strip()
    if not text:
        return reply(chat_id, thread_id, "В этом сообщении нет текста, чтобы прочитать его вслух.")
    tg("sendChatAction", chat_id=chat_id, message_thread_id=thread_id, action="record_voice")
    path = speak(text)
    if not path:
        return reply(chat_id, thread_id, "Не удалось синтезировать голос — смотри daemon.log.")
    send_voice(chat_id, thread_id, path)
    hint = voice_hint()
    if hint:
        reply(chat_id, thread_id, hint.strip())


def download(file_id, name):
    """Фото/файл/голосовое из Telegram → папка inbox; возвращает path или None."""
    got = tg("getFile", file_id=file_id)
    if not got or not got.get("file_path"):
        return None
    INBOX.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w.\-]+", "_", name)[-80:] or "file"
    dest = INBOX / f"{int(time.time() * 1000)}_{safe}"
    try:
        tg_before()
        with urllib.request.urlopen(
            "https://api.telegram.org/file/bot" + bot_token() + "/" + got["file_path"], timeout=120
        ) as r:
            dest.write_bytes(r.read())
        tg_transport(True)
    except (urllib.error.URLError, OSError) as e:
        tg_transport(False)
        log(f"download {name}: {e}")
        return None
    return dest


def stt_settings():
    """Настройки расшифровки: config.json → stt {engine, python, model, hotwords, language, api}; env поверх.
    engine: auto (OpenRouter → Qwen3-ASR → whisper), openrouter, qwen3-asr, whisper."""
    st = load(CFG, {}).get("stt") or {}
    api = st.get("api") or {}
    key_file = os.path.expanduser(os.environ.get("TGCODE_STT_KEY_FILE") or api.get("key_file") or str(STATE / "openrouter.key"))
    return {
        "engine": os.environ.get("TGCODE_STT_ENGINE") or st.get("engine") or "auto",
        "python": os.path.expanduser(os.environ.get("TGCODE_STT_PYTHON") or st.get("python") or QWEN_ASR["python"]),
        "model": os.environ.get("TGCODE_STT_MODEL") or st.get("model") or QWEN_ASR["model"],
        "hotwords": [str(x) for x in (st.get("hotwords") or [])][:60],
        "language": st.get("language") or "Russian",
        "api": {
            "key_file": key_file,
            "model": os.environ.get("TGCODE_STT_API_MODEL") or api.get("model") or "openai/gpt-transcribe",
            "url": os.environ.get("TGCODE_STT_API_URL") or api.get("url") or "https://openrouter.ai/api/v1/audio/transcriptions",
            "language": api.get("language") or "ru",
            "prompt": api.get("prompt"),
            "timeout": float(api.get("timeout") or 90),
        } if os.path.exists(key_file) else None,
    }


def transcribe_api(path, st):
    """Голосовое → текст через OpenRouter. Ключ читается из файла и нигде не печатается.
    25.12 на 32 реальных голосовых openai/gpt-transcribe оказался точнее всех: пунктуация всегда,
    71 из 72 терминов узнал, ~$0.005 за минуту аудио."""
    api = st.get("api") or {}
    try:
        key = open(api["key_file"]).read().strip()
    except (OSError, KeyError):
        return None
    fmt = path.suffix.lstrip(".").lower() or "ogg"
    body = {"model": api["model"], "language": api["language"],
            "input_audio": {"data": base64.b64encode(path.read_bytes()).decode(), "format": fmt}}
    if st["hotwords"]:
        body["prompt"] = api.get("prompt") or ("Разговор с ИИ-ассистентом о работе. Слова, которые встречаются: " + ", ".join(st["hotwords"]) + ".")
    req = urllib.request.Request(
        api["url"], data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=api.get("timeout", 90)) as r:
            js = json.load(r)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            err = json.loads(e.read()).get("error") or {}
            detail = str(err.get("message") or err)[:200]
        except (ValueError, AttributeError):  # noqa: BLE001
            pass
        raise RuntimeError(f"openrouter {e.code}: {detail}") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise RuntimeError(f"openrouter: {e}") from None
    text = (js.get("text") or "").strip()
    cost = (js.get("usage") or {}).get("cost")
    return text or None, cost


def qwen_available(py):
    """Есть ли в этом окружении mlx-audio с Qwen3-ASR (проверяется один раз за запуск)."""
    global _QWEN_OK
    if _QWEN_OK is None:
        if not os.path.exists(py):
            _QWEN_OK = False
        else:
            try:
                r = subprocess.run([py, "-c", "import mlx_audio.stt.models.qwen3_asr"], capture_output=True, text=True, timeout=120)
                _QWEN_OK = r.returncode == 0
            except subprocess.SubprocessError:
                _QWEN_OK = False
        if not _QWEN_OK:
            log("расшифровка: mlx-audio с Qwen3-ASR не найден — остаюсь на mlx-whisper "
                "(pip install mlx-audio в окружении stt.python)")
    return _QWEN_OK


def transcribe_qwen(wav, st):
    code = (
        "import json,sys;import mlx_audio.stt as stt;"
        "m=stt.load(sys.argv[1]);kw={};lang=sys.argv[2];"
        "kw.update({'language':lang} if lang and lang!='-' else {});"
        "hot=json.loads(sys.argv[3]);kw.update({'hotwords':hot} if hot else {});"
        "r=m.generate(sys.argv[4],**kw);t=r.text if hasattr(r,'text') else str(r);"
        "print(json.dumps(t,ensure_ascii=False))"
    )
    r = subprocess.run(
        [st["python"], "-c", code, st["model"], st["language"], json.dumps(st["hotwords"], ensure_ascii=False), str(wav)],
        capture_output=True, text=True, timeout=900,
    )
    if r.returncode != 0:
        raise RuntimeError("qwen3-asr: " + r.stderr.strip()[-300:])
    text = json.loads(r.stdout.strip().splitlines()[-1]).strip()
    return text or None


def transcribe(path):
    """Голосовое → текст. Порядок: OpenRouter (openai/gpt-transcribe) → Qwen3-ASR (mlx-audio, пунктуация и
    горячие слова) → mlx-whisper. Каждый следующий включается, если предыдущий не ответил. Возвращает текст или None."""
    st = stt_settings()
    py = WHISPER["python"]
    ffmpeg = shutil.which("ffmpeg") or "/opt/homebrew/bin/ffmpeg"
    order = []
    if st["engine"] in ("auto", "openrouter") and st.get("api"):
        order.append("openrouter")
    if st["engine"] in ("auto", "openrouter", "qwen3-asr") and qwen_available(st["python"]):
        order.append("qwen3-asr")
    if st["engine"] in ("auto", "openrouter", "qwen3-asr", "whisper") and os.path.exists(py):
        order.append("whisper")
    if not order or not os.path.exists(ffmpeg):
        log("голосовое: нечего использовать — нет ключа OpenRouter, mlx-audio, mlx-whisper или ffmpeg")
        return None
    wav = path.with_name(path.stem + ".16k.wav")   # отдельное имя: на входе бывает уже .wav
    text, used = None, None
    t0 = time.time()
    try:
        for k, engine in enumerate(order):
            try:
                if engine == "openrouter":
                    text, _cost = transcribe_api(path, st)
                else:
                    if not wav.exists():
                        subprocess.run(
                            [ffmpeg, "-y", "-loglevel", "error", "-i", str(path), "-ar", "16000", "-ac", "1", str(wav)],
                            check=True, timeout=180,
                        )
                    if engine == "qwen3-asr":
                        text = transcribe_qwen(wav, st)
                    else:
                        code = (
                            "import json,sys,mlx_whisper;"
                            "r=mlx_whisper.transcribe(sys.argv[1],path_or_hf_repo=sys.argv[2],language=sys.argv[3],"
                            "initial_prompt=sys.argv[4],condition_on_previous_text=False);"
                            "print(json.dumps(r['text'],ensure_ascii=False))"
                        )
                        r = subprocess.run(
                            [py, "-c", code, str(wav), WHISPER["model"], WHISPER["language"],
                             "Расшифровка голосового сообщения: с запятыми, точками и заглавными буквами."],
                            capture_output=True, text=True, timeout=900,
                        )
                        if r.returncode != 0:
                            raise RuntimeError("whisper: " + r.stderr.strip()[-300:])
                        text = json.loads(r.stdout.strip().splitlines()[-1]).strip() or None
            except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as e:  # noqa: BLE001
                log(f"голосовое: {engine} не ответил: {e}" + (f" — перехожу на {order[k + 1]}" if k + 1 < len(order) else ""))
                text = None
                continue
            if text:
                used = engine
                break
            log(f"голосовое: {engine} вернул пустой текст" + (f" — перехожу на {order[k + 1]}" if k + 1 < len(order) else ""))
    finally:
        try:
            wav.unlink()
        except OSError:
            pass
    if text:
        log(f"голосовое: {used}, {len(text)} знаков, {time.time() - t0:.1f} с")
    return text


# ── команды ────────────────────────────────────────────────────────────────────
def cmd_new(chat_id, thread_id, text):
    title = text.partition(" ")[2].strip() or f"Session {time.strftime('%d.%m %H:%M')}"
    try:
        ses = oc("POST", "/api/session", body={"title": title, "location": {"directory": str(HOME)}})
    except Exception as e:  # noqa: BLE001
        log(f"/new: {e}")
        return reply(chat_id, thread_id, f"Could not create the session: {e}")
    topic = make_topic(ses["id"], title)
    if not topic:
        return reply(chat_id, thread_id, "Session created, but the topic failed — the bot needs “Manage topics”.")
    reply(chat_id, topic, f"Session “{title}” created. Write here — it goes to that session.")


def cmd_list(chat_id, thread_id):
    try:
        sessions = recent_sessions(15)
    except Exception as e:  # noqa: BLE001
        log(f"/list: {e}")
        return reply(chat_id, thread_id, f"Could not list sessions: {e}")
    topics = load(TOPICS, {})
    lines = ["Recent sessions:"]
    for i, s in enumerate(sessions, 1):
        mark = "💬" if topics.get(s["id"], {}).get("topic") else "·"
        lines.append(f"{i}. {mark} {(s.get('title') or 'Untitled')[:60]}")
    lines.append("\n/topic <n> — create a topic for a session")
    reply(chat_id, thread_id, "\n".join(lines))


def cmd_topic(chat_id, thread_id, arg):
    try:
        n = int(arg.split()[0])
    except (ValueError, IndexError):
        return reply(chat_id, thread_id, "Format: /topic <n from /list>")
    sessions = recent_sessions(15)
    if not 1 <= n <= len(sessions):
        return reply(chat_id, thread_id, "No such number in the list.")
    s = sessions[n - 1]
    topic = make_topic(s["id"], s.get("title"))
    if not topic:
        return reply(chat_id, thread_id, "Could not create the topic — check the bot's “Manage topics” right.")
    reply(chat_id, topic, f"Topic for “{(s.get('title') or 'Untitled')[:80]}” is ready. Write here.")


# ── привязка группы ────────────────────────────────────────────────────────────
def seed_topics():
    """Топики для 12 недавних сессий — один раз, когда у бота есть права."""
    cfg = load(CFG, {})
    if cfg.get("seeded"):
        return
    made = 0
    for s in reversed(recent_sessions(12)):
        if make_topic(s["id"], s.get("title")):
            made += 1
            time.sleep(0.4)
        else:
            break          # прав не дали — попробуем, когда дадут
    if made:
        cfg = load(CFG, {})
        cfg["seeded"] = True
        save(CFG, cfg)
        log(f"topics created for {made} recent sessions")


def bind_group(chat):
    """Первая супергруппа, куда бота добавили, становится зеркалом."""
    cfg = load(CFG, {})
    if cfg.get("chat_id") == chat["id"]:
        return
    cfg["chat_id"] = chat["id"]
    cfg["title"] = chat.get("title", "")
    cfg["bound_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    save(CFG, cfg)
    log(f"group bound: {chat.get('title')} {chat['id']}")
    reply(chat["id"], 1, f"Mirror connected to “{chat.get('title', '')}”.\n\n{HELP}")
    seed_topics()


# ── обработка обновлений ───────────────────────────────────────────────────────
def is_owner(user):
    uid = (user or {}).get("id")
    if not uid or (user or {}).get("is_bot"):
        return False
    cfg = load(CFG, {})
    if cfg.get("user_id"):
        return uid == cfg["user_id"]
    # владелец ещё не назначен: им становится первый, кто написал команду в группе
    if cfg.get("chat_id"):
        cfg["user_id"] = uid
        save(CFG, cfg)
        log(f"owner set: {uid}")
        return True
    return False


def _rich_inline(items):
    """Внутренности абзаца rich-сообщения → строка: строки, жирный/курсив/код/ссылки, формулы."""
    out = []
    for it in items or []:
        if isinstance(it, str):
            out.append(it)
        elif isinstance(it, list):          # rich_texts — список цитат, каждая — список частей
            out.append(_rich_inline(it))
        elif isinstance(it, dict):
            kind = it.get("type")
            if kind == "mathematical_expression":
                out.append("$" + str(it.get("expression") or "") + "$")
            elif it.get("text") is not None:
                x = it["text"]
                if isinstance(x, (list, dict)):
                    s = _rich_inline(x if isinstance(x, list) else [x])
                else:
                    s = str(x)
                url = it.get("url")
                if url and url not in (s, s + "/"):
                    s = f"{s} ({url})"
                out.append(s)
            elif it.get("children"):
                out.append(_rich_inline(it["children"]))
            elif it.get("blocks"):
                out.append(_rich_blocks(it["blocks"]))
            elif it.get("custom_emoji_id") or it.get("emoji"):
                out.append(str(it.get("emoji") or "‌"))
        elif it is not None:
            out.append(str(it))
    return "".join(out)


def _rich_blocks(blocks):
    """Блоки rich-сообщения → текст: абзацы, цитаты, списки, код, таблицы."""
    out = []
    for b in blocks or []:
        if not isinstance(b, dict):
            continue
        kind = b.get("type")
        if kind == "table":
            for row in b.get("cells") or []:
                cells = [str((c.get("text") if isinstance(c, dict) else c) or "") for c in (row or [])]
                out.append(" | ".join(cells) + "\n")
        elif kind == "list":
            for item in b.get("items") or []:
                out.append(str((item or {}).get("label") or "•") + " " + _rich_blocks((item or {}).get("blocks")).strip() + "\n")
        elif b.get("blocks"):
            out.append(_rich_blocks(b["blocks"]))
        elif b.get("text") is not None:
            x = b["text"]
            out.append((x + "\n") if isinstance(x, str) else (_rich_inline(x) + "\n"))
        elif kind == "heading":
            out.append("\n")
    return "".join(out)


def plain_text_of(m):
    """Текст сообщения любым способом: text, rich_message (блоки бота), подпись, иначе описание медиа."""
    if not m:
        return ""
    t = (m.get("text") or "").strip()
    if t:
        return t
    rich = m.get("rich_message") or {}
    t = (rich.get("text") or "").strip()
    if t:
        return t
    t = _rich_blocks(rich.get("blocks")).strip()
    if t:
        return t
    t = (m.get("caption") or "").strip()
    if t:
        return t
    for key, label in (("photo", "фото"), ("video", "видео"), ("video_note", "видеосообщение"), ("voice", "голосовое"),
                       ("audio", "аудио"), ("document", "файл"), ("sticker", "стикер"), ("animation", "анимация")):
        if m.get(key):
            return f"[{label}]"
    return ""


def reply_context(msg):
    """Ответ (reply) или цитата в Telegram → префикс промпта.

    21.12: сессия получала только текст Льва и не видела, на какое сообщение он отвечает
    («цитаты до меня не доезжают»). Теперь в промпте стоит, на что ответ: выделенный фрагмент
    (quote) или начало того сообщения; кто его автор — бот или сам Лев."""
    r = msg.get("reply_to_message") or {}
    info = msg.get("reply_to") or {}
    if msg.get("quote") or info or r:
        # журнал сырых полей ответа: структура у Telegram меняется, а проверить с телефона могу не я
        dbg = {k: msg.get(k) for k in ("quote", "reply_to") if msg.get(k) is not None}
        dbg["reply_to_message_keys"] = sorted(k for k in r.keys() if k not in ("text", "caption", "rich_message"))
        dbg["reply_to_message_quote"] = r.get("quote")
        dbg["has_text"] = bool(r.get("text")), bool(r.get("rich_message"))
        log("reply fields: " + json.dumps(dbg, ensure_ascii=False)[:700])
    if r.get("forum_topic_created") or r.get("general_forum_topic_created"):
        r = {}                                   # ответ на «корень» топика — не ответ на сообщение
    q = msg.get("quote") or info.get("quote") or {}
    # Цитата из «богатого» сообщения бота лежит не в text, а в rich_texts (Bot API: «Quotes from rich messages»)
    qtext = (q.get("text") or "").strip() or _rich_inline(q.get("rich_texts")).strip()
    rtext = plain_text_of(r)
    ext = msg.get("external_reply") or {}
    etext = ((ext.get("text") or ext.get("title") or "").strip()) if isinstance(ext, dict) else ""
    if not qtext and not rtext and not etext:
        return ""
    out = []
    if etext:
        cut = etext[:900] + ("…" if len(etext) > 900 else "")
        out.append("[Ответ в Telegram на сообщение из другого чата:]")
        out.append("> " + cut.replace("\n", "\n> "))
    else:
        origin = info.get("origin") or {}
        sender = origin.get("sender_user") or r.get("from") or {}
        if origin.get("type") == "hidden_user" or origin.get("type") == "channel":
            who = "сообщения из канала «%s»" % (origin.get("sender_chat_name") or "—")
        elif sender.get("is_bot"):
            who = "сообщения бота"
        else:
            who = "сообщения хозяина"
        if qtext:
            out.append(f"[Ответ в Telegram на выделенный фрагмент {who}:]")
            out.append("> " + qtext.replace("\n", "\n> "))
            if rtext and rtext != qtext:
                head = rtext[:240].replace("\n", " ")
                tail = "…" if len(rtext) > 240 else ""
                out.append("[то сообщение начинается: «" + head + tail + "»]")
        else:
            cut = rtext[:900] + ("…" if len(rtext) > 900 else "")
            out.append(f"[Ответ в Telegram на {who}:]")
            out.append("> " + cut.replace("\n", "\n> "))
    out.append("—")
    return "\n".join(out) + "\n"


def handle_message(msg):
    chat = msg.get("chat") or {}
    if chat.get("type") not in ("supergroup", "group"):
        return
    user = msg.get("from") or {}
    text = (msg.get("text") or msg.get("caption") or "").strip()
    cfg = load(CFG, {})
    # группа ещё не привязана: бота добавили в группу, но кто владелец — неизвестно.
    # Владельцем становится первый человек, написавший здесь /start.
    if not cfg.get("chat_id"):
        if text.split(" ")[0].split("@")[0] == "/start" and not user.get("is_bot"):
            bind_group(chat)
            cfg = load(CFG, {})
            cfg["user_id"] = user["id"]
            save(CFG, cfg)
            log(f"owner set: {user['id']}")
            tg("setMyCommands", commands=COMMANDS, scope={"type": "chat", "chat_id": chat["id"]})
        else:
            return
    if chat["id"] != cfg.get("chat_id") or not is_owner(user):
        return
    thread = msg.get("message_thread_id") or 1
    if text.startswith("/"):
        cmd, _, arg = text.partition(" ")
        cmd = cmd.split("@")[0]
        if cmd in ("/start", "/help"):
            return reply(chat["id"], thread, HELP)
        if cmd == "/new":
            return cmd_new(chat["id"], thread, text)
        if cmd == "/list":
            return cmd_list(chat["id"], thread)
        if cmd == "/topic":
            return cmd_topic(chat["id"], thread, arg)
        if cmd == "/voice":
            return cmd_voice(chat["id"], thread, arg, msg, user["id"])
        return
    files = []
    voice = False
    pending = load(SETUP, {}).get(str(user.get("id")))
    if msg.get("voice") and pending and time.time() - pending.get("ts", 0) < 900:
        # после /voice setup голосовое — образец голоса, а не промпт
        return handle_voice_reference(chat, thread, msg)
    if msg.get("voice") or msg.get("video_note"):
        src = msg.get("voice") or msg.get("video_note")
        p = download(src["file_id"], "voice.ogg")
        mark_seen(chat["id"], msg["message_id"])
        text = transcribe(p) if p else None
        if not text:
            return tg("sendMessage", chat_id=chat["id"], message_thread_id=thread,
                      reply_parameters={"message_id": msg["message_id"]},
                      text="Не расслышал голосовое — напиши текстом.")
        voice = True
        # Расшифровка — ответом бота на само голосовое, только в топик (в сессию не идёт): видно, что дошло
        # и что именно расслышано (Лев, 27.12: «не ставится реакция, и я не понимаю, расшифровано оно или нет»).
        tg("sendMessage", chat_id=chat["id"], message_thread_id=thread,
           reply_parameters={"message_id": msg["message_id"]}, parse_mode="HTML",
           text="🎙 <b>Расшифровка голосового</b>\n<blockquote expandable>" + esc(text)[:3500] + "</blockquote>")
        log(f"расшифровка голосового → ответом в топик {thread}")
    elif msg.get("photo"):
        big = max(msg["photo"], key=lambda s: s.get("file_size") or 0)
        p = download(big["file_id"], "photo.jpg")
        if p:
            files.append({"uri": "file://" + str(p), "name": p.name})
    elif msg.get("document"):
        d = msg["document"]
        p = download(d["file_id"], d.get("file_name") or "document")
        if p:
            files.append({"uri": "file://" + str(p), "name": p.name})
    if not text and not files:
        return
    sid = session_by_topic(thread)
    if not sid:
        if thread != 1:
            reply(chat["id"], thread, "This topic is not linked to a session. /list — sessions, /topic <n> — link, /new — new.")
        return
    if not text:
        text = "Посмотри вложение."
    # на что ответ (reply/цитата) — в текст промпта: иначе сессия не знает, к чему относилась реплика
    context = reply_context(msg)
    try:
        send_prompt(sid, context + text, files or None)
    except Exception as e:  # noqa: BLE001
        log(f"prompt → {sid}: {e}")
        return reply(chat["id"], thread, f"Could not pass it to the session: {e}")
    if not voice:
        mark_seen(chat["id"], msg["message_id"])


def handle_callback(q):
    """Нажатие кнопки под запросом разрешения → ответ серверу OpenCode."""
    if not is_owner(q.get("from")):
        return
    parts = (q.get("data") or "").split("|")
    if len(parts) != 3 or parts[0] != "perm":
        return
    _, decision, key = parts
    item = load(PERMS, {}).get(key)
    msg = q.get("message") or {}
    if not item:
        tg("answerCallbackQuery", callback_query_id=q["id"], text="The request is no longer active")
        return
    try:
        oc("POST", f"/api/session/{item['sid']}/permission/{item['rid']}/reply", body={"decision": decision})
    except Exception as e:  # noqa: BLE001
        log(f"permission {decision} {key}: {e}")
        return tg("answerCallbackQuery", callback_query_id=q["id"], text=f"Failed: {e}")
    perms = load(PERMS, {})
    perms.pop(key, None)
    save(PERMS, perms)
    if msg.get("message_id"):
        tg("editMessageText", chat_id=msg["chat"]["id"], message_thread_id=msg.get("message_thread_id"),
           message_id=msg["message_id"], text=esc(msg.get("text")) + f"\n\n{LABEL.get(decision, decision)}",
           parse_mode="HTML")
    tg("answerCallbackQuery", callback_query_id=q["id"], text=LABEL.get(decision, "Done"))
    log(f"permission {decision}: {item['sid']} {item['rid']}")


def handle_member(update):
    """Бота повысили до админа — досеиваем топики."""
    m = update.get("my_chat_member") or {}
    chat = m.get("chat") or {}
    if chat.get("type") not in ("supergroup", "group"):
        return
    if load(CFG, {}).get("chat_id") != chat["id"]:
        return
    if ((m.get("new_chat_member") or {}).get("status") or "") == "administrator":
        log("bot is now an administrator")
        seed_topics()


def main():
    if not bot_token():
        sys.exit("bot token not found")
    install_transport()
    chat_id = load(CFG, {}).get("chat_id")
    log(f"start, group: {chat_id or 'not bound'}")
    if chat_id:
        tg("setMyCommands", commands=COMMANDS, scope={"type": "chat", "chat_id": chat_id})
    offset = load(OFFSET, {}).get("offset")
    while True:
        params = {"timeout": 30, **({"offset": offset} if offset is not None else {})}
        tg_before()
        try:
            with urllib.request.urlopen(
                "https://api.telegram.org/bot" + bot_token() + "/getUpdates",
                data=urllib.parse.urlencode(params).encode(), timeout=45,
            ) as r:
                body = json.load(r)
            tg_transport(True)
        except ValueError:
            tg_transport(True)       # ответ пришёл, но не JSON — транспорт в порядке
            log(f"getUpdates: {e}")
        except socket.timeout:
            pass                     # «The read operation timed out»: долгий опрос без событий, не сбой
        except (urllib.error.URLError, OSError) as e:
            if isinstance(getattr(e, "reason", None), (socket.timeout, TimeoutError)):
                continue
            tg_transport(False)
            log(f"getUpdates: {e}")
            time.sleep(5)
            continue
        if not body.get("ok"):
            log(f"getUpdates: {body.get('description')}")
            time.sleep(5)
            continue
        for u in body.get("result", []):
            offset = u["update_id"] + 1
            try:
                if "message" in u:
                    handle_message(u["message"])
                elif "callback_query" in u:
                    handle_callback(u["callback_query"])
                elif "my_chat_member" in u:
                    handle_member(u)
            except Exception as e:  # noqa: BLE001
                log(f"update {u.get('update_id')}: {e}")
        save(OFFSET, {"offset": offset})


if __name__ == "__main__":
    main()
