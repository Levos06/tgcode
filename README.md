# tgcode

**Telegram as a mirror of [OpenCode](https://opencode.ai).** One forum topic per session: write to the topic from your phone, the message becomes a prompt in that session; the assistant's replies come back to the same topic from the bot.

**tgcode — зеркало OpenCode в Telegram.** Один топик = одна сессия: пишешь в топик с телефона — сообщение уходит промптом в сессию, ответы ассистента приходят в тот же топик от бота.

```
Telegram topic «OCC Unlooping»                  OpenCode session
┌────────────────────────────────┐            ┌──────────────────────────┐
│ you:  «что с петлями на a2?»   │ ──daemon──▶│ prompt                   │
│ bot:  👀 (получено)            │            │ …working…  («печатает…») │
│ bot:  Жду разрешения [✅][⛔]   │ ◀──plugin──│ permission.asked         │
│ bot:  Петли 12/582, обрывы 30  │ ◀──plugin──│ answer (rich message)    │
└────────────────────────────────┘            └──────────────────────────┘
```

## What it does

| Direction | Piece | How |
|---|---|---|
| Session → topic | `plugin/` (OpenCode plugin) | listens to `session.text.ended`, posts the reply from the bot |
| Topic → session | `daemon/tg_mirror.py` (launchd agent) | long-polls Bot API, posts your message as a prompt |

- **Native formatting.** Replies go as Telegram *rich messages* (`sendRichMessage`, GitHub-flavored Markdown): tables, `$formulas$`, lists, quotes and code are rendered by Telegram itself, up to 32 768 characters per message. Dollars that are not formulas are escaped, so «~$4,55, остаток $6,72» stays text instead of turning into a formula. If Telegram rejects the markup, a fallback path sends HTML chunks and renders heavy formulas to PNG locally with matplotlib.
- **Your messages stay yours.** When you write in Telegram, the bot does not repeat it. When you write in the desktop app, the bot shows your prompt in the topic as «💬 You», so it is clear whose line it is.
- **Permissions from the phone.** When a session asks for a permission, the topic gets a message with **Allow / Always / Deny** buttons.
- **Only your own sessions get topics.** A session started by another session (through the `opencode` CLI: `api post /api/session …`, `run …`) is not mirrored and gets no topic, like a subagent. The plugin tells it by the `cli starting` line the CLI writes to the OpenCode server log right before the request; a session you start in the app has no such line at birth. A permission request from such a session goes to the General topic so it never hangs unnoticed (`child_permissions: false` in `config.json` turns this off). `/topic <n>` adds a topic by hand.
- **Seen + typing.** The bot reacts 👀 to your message the moment it is accepted and shows «typing…» while the session works.
- **Photos, files and voice.** Photos and files go to the session as attachments. Voice notes are transcribed and sent as text. The chain is: `openai/gpt-transcribe` through OpenRouter when a key file is present (the most accurate on a 32-note Russian test: punctuation everywhere, 71 of 72 domain terms), then local **Qwen3-ASR** via `mlx-audio` (punctuation, capital letters, a *hotwords* list), then `mlx-whisper`. Each step only runs if the previous one did not answer. Audio leaves the machine only in the first step — delete the key file to stay fully local.
- **Replies and quotes travel with the message.** If you reply to a message in the topic (or quote a fragment of it), the prompt starts with what you are answering: the quoted fragment, or the beginning of that message, and whose it was — the bot's or yours. Rich messages from the bot are flattened to text for this.
- **Voice replies.** The bot can answer with voice notes too: `/voice on` in a topic sends every reply there as a voice note as well, `/voice <text>` reads arbitrary text, `/voice` in reply to a bot message reads that message. The default voice is a neutral synthetic one shipped with the repository; a user can switch to their own with `/voice setup` by recording 5–7 seconds. Synthesis is local: Qwen3-TTS via `mlx-audio`, or the built-in macOS `say` voice.
- **Failure notice.** If a session dies with an error, the topic gets the error instead of silence.

## Requirements

- OpenCode V2 with the background service (`opencode service status`) — the daemon talks to it over `http://127.0.0.1:49374`.
- macOS or Linux with Python 3.9+ (the daemon is stdlib-only) and Node/Bun, which OpenCode already uses for plugins.
- A Telegram bot (@BotFather) and a **supergroup with topics enabled**, where the bot is an **administrator with “Manage topics”**.
- Optional: `mlx-audio` (Qwen3-ASR) or `mlx-whisper`, plus `ffmpeg`, for voice notes; `matplotlib` for the formula fallback.

## Install

```bash
git clone https://github.com/Levos06/tgcode ~/tgcode
bash ~/tgcode/install/install.sh      # asks for the bot token once, registers the plugin, starts the daemon
```

Then in Telegram: create the supergroup, add the bot as administrator (with *Manage topics*), and send **`/start`** in it. The group gets bound and you become its owner.

On Linux, run the daemon under systemd or a supervisor instead of launchd:

```bash
TGCODE_HOME=~/.config/tgcode python3 ~/tgcode/daemon/tg_mirror.py
```

## Commands in the group

| Command | Effect |
|---|---|
| `/new [title]` | new session with a topic |
| `/list` | 15 recent sessions (💬 marks those with a topic) |
| `/topic <n>` | create a topic for a session from the list |
| `/voice <text>` | read the text aloud as a voice note |
| `/voice` (in reply to the bot) | read that message aloud |
| `/voice on` / `/voice off` | also send the replies in this topic as voice notes |
| `/voice setup` | record 5–7 seconds of your voice: the next voice note you send becomes the reference |
| `/voice default` | back to the bundled synthetic voice |

Answers that could not reach Telegram (network dropped at the wrong moment) are queued and retried every 20 seconds for up to a day, in order, instead of being lost.

## Configuration

Nothing sensitive lives in the repository. All secrets are read at runtime:

| What | Where it is read from |
|---|---|
| Bot token | env `TGCODE_BOT_TOKEN`, or a `TG_TOKEN=` line in `$TGCODE_TOKEN_FILE`, `~/.config/tgcode/bot.env` |
| OpenCode server password | env `OPENCODE_PASSWORD`, or `~/.config/opencode/service.json` |
| OpenCode server URL | env `OPENCODE_SERVER` (default `http://127.0.0.1:49374`) |
| OpenCode server log (to recognise sessions started by other sessions) | env `TGCODE_OC_LOG` (default `~/.local/share/opencode/log/opencode.log`); `config.json` → `child_permissions` (default `true`: their permission requests go to the General topic) |
| State directory | env `TGCODE_HOME` (default `~/.config/tgcode`) |
| Whisper (fallback) | env `TGCODE_WHISPER_PYTHON`, `TGCODE_WHISPER_MODEL` (default `mlx-community/whisper-large-v3-turbo`), `TGCODE_WHISPER_LANGUAGE` (default `ru`) |
| Speech-to-text | `config.json` → `stt`: `engine` (`auto`, `openrouter`, `qwen3-asr`, `whisper`), `python`, `model` (default `mlx-community/Qwen3-ASR-1.7B-8bit`), `language`, `hotwords` (list), `api` {`key_file` (default `~/.config/tgcode/openrouter.key`), `model` (default `openai/gpt-transcribe`), `url`}. Env overrides: `TGCODE_STT_ENGINE`, `TGCODE_STT_PYTHON`, `TGCODE_STT_MODEL`, `TGCODE_STT_KEY_FILE`, `TGCODE_STT_API_MODEL`, `TGCODE_STT_API_URL` |

State in `TGCODE_HOME`: `config.json` (chat and owner id), `topics.json` (session ↔ topic), `children.json` (sessions started by other sessions: no topic), `injected.json`, `permissions.json`, `inbox/` (received files), `daemon.log`.

For voice notes:

```bash
python3 -m venv ~/.venvs/tgcode && ~/.venvs/tgcode/bin/pip install mlx-audio mlx-whisper   # Apple Silicon
```

`mlx-audio` brings Qwen3-ASR (about 2 GB, downloaded on first use). On Russian voice notes `whisper-large-v3-turbo` drops punctuation in roughly a third of messages; Qwen3-ASR keeps it and is 30× faster than real time on an M-series Mac. Put your own vocabulary in `stt.hotwords`:
```json
"stt": {
  "engine": "auto",
  "python": "~/.venvs/tgcode/bin/python",
  "model": "mlx-community/Qwen3-ASR-1.7B-8bit",
  "language": "Russian",
  "hotwords": ["OpenCode", "Telegram", "pretrain", "midtrain"]
}
```

To use the API first, put an OpenRouter key into `~/.config/tgcode/openrouter.key` (mode 600) — nothing else to configure. `openai/gpt-transcribe` costs about $0.005 per minute of audio and answers in ~2 s; `stt.api.prompt` overrides the context prompt that is otherwise built from the hotwords.

For voice replies, no setup is needed: the default is a neutral **synthetic voice bundled in the repository** (`tts/voices/default.wav`). To read in the user's own voice, the bot asks for a 5–7 second voice note (`/voice setup`), transcribes it locally and uses it as the cloning reference — nothing is uploaded anywhere.

Synthesis needs `mlx-audio` in some environment; `tts.py` re-runs itself there via `--python`. Point the daemon at it in `config.json` (the key is optional — without `mlx-audio` the built-in macOS `say` voice is used):

```json
"tts": { "python": "~/.venvs/mlxtts/bin/python" }
```

Code blocks, tables and formulas are not read aloud, only the prose, up to 1200 characters.

## Notes and limits

- The plugin is loaded once per OpenCode *project*; only the instance of the session's own project mirrors it (otherwise each loaded project sends a copy).
- Only the owner's messages become prompts; other members are ignored. Subagent sessions are not mirrored.
- Only this daemon may call `getUpdates` for the bot — a second consumer with the same token breaks the update queue.
- One-time pairing links (`opencode pair`) must not be sent through Telegram: the link preview consumes the token within seconds.
- The mirror needs the Mac to be awake: the daemon and the plugin live next to the server.

## Troubleshooting

| Symptom | Check |
|---|---|
| `createForumTopic: not enough rights` | make the bot an administrator with *Manage topics*; it finishes the setup on its own |
| Replies do not arrive | OpenCode server log, lines `[tg-mirror]`; is the group bound (`config.json`)? |
| Messages do not reach the session | `tail ~/.config/tgcode/daemon.log`; `launchctl list \| grep tgcode` |
| Voice is not transcribed | `ffmpeg` on PATH, and `stt.python` (default `~/.venvs/tgcode/bin/python`) with `mlx_audio` or `mlx_whisper`; the chosen engine is logged in `daemon.log` as `голосовое: qwen3-asr …` or `… whisper …` |

## License

MIT
