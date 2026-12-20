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

- **Native formatting.** Replies go as Telegram *rich messages* (`sendRichMessage`, GitHub-flavored Markdown): tables, `$formulas$`, lists, quotes and code are rendered by Telegram itself, up to 32 768 characters per message. If Telegram rejects the markup, a fallback path sends HTML chunks and renders heavy formulas to PNG locally with matplotlib.
- **Your messages stay yours.** When you write in Telegram, the bot does not repeat it. When you write in the desktop app, the bot shows your prompt in the topic as «💬 You», so it is clear whose line it is.
- **Permissions from the phone.** When a session asks for a permission, the topic gets a message with **Allow / Always / Deny** buttons.
- **Seen + typing.** The bot reacts 👀 to your message the moment it is accepted and shows «typing…» while the session works.
- **Photos, files and voice.** Photos and files go to the session as attachments. Voice notes are transcribed locally with `mlx-whisper` and sent as text.
- **Voice replies.** The bot can answer with voice notes too: `/voice on` in a topic sends every reply there as a voice note as well, `/voice <text>` reads arbitrary text, `/voice` in reply to a bot message reads that message. Synthesis is local: Qwen3-TTS via `mlx-audio` with voice cloning from a reference recording, or the built-in macOS `say` voice.
- **Failure notice.** If a session dies with an error, the topic gets the error instead of silence.

## Requirements

- OpenCode V2 with the background service (`opencode service status`) — the daemon talks to it over `http://127.0.0.1:49374`.
- macOS or Linux with Python 3.9+ (the daemon is stdlib-only) and Node/Bun, which OpenCode already uses for plugins.
- A Telegram bot (@BotFather) and a **supergroup with topics enabled**, where the bot is an **administrator with “Manage topics”**.
- Optional: `mlx-whisper` + `ffmpeg` for voice notes, `matplotlib` for the formula fallback.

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

Answers that could not reach Telegram (network dropped at the wrong moment) are queued and retried every 20 seconds for up to a day, in order, instead of being lost.

## Configuration

Nothing sensitive lives in the repository. All secrets are read at runtime:

| What | Where it is read from |
|---|---|
| Bot token | env `TGCODE_BOT_TOKEN`, or a `TG_TOKEN=` line in `$TGCODE_TOKEN_FILE`, `~/.config/tgcode/bot.env` |
| OpenCode server password | env `OPENCODE_PASSWORD`, or `~/.config/opencode/service.json` |
| OpenCode server URL | env `OPENCODE_SERVER` (default `http://127.0.0.1:49374`) |
| State directory | env `TGCODE_HOME` (default `~/.config/tgcode`) |
| Whisper | env `TGCODE_WHISPER_PYTHON`, `TGCODE_WHISPER_MODEL` (default `mlx-community/whisper-large-v3-turbo`), `TGCODE_WHISPER_LANGUAGE` (default `ru`) |

State in `TGCODE_HOME`: `config.json` (chat and owner id), `topics.json` (session ↔ topic), `injected.json`, `permissions.json`, `inbox/` (received files), `daemon.log`.

For voice notes:

```bash
python3 -m venv ~/.venvs/tgcode && ~/.venvs/tgcode/bin/pip install mlx-whisper   # Apple Silicon
```

For voice replies, add a `tts` block to `config.json`. Without it the built-in macOS `say` voice is used:

```json
"tts": {
  "engine": "qwen",
  "python": "~/.venvs/mlxtts/bin/python",
  "ref": "~/my-voice.wav",
  "ref_text": "what is said in the reference recording",
  "model": "Qwen/Qwen3-TTS-12Hz-0.6B-Base"
}
```

`mlx-audio` goes into `python`'s environment; `ref` is 3–20 seconds of clean speech and `ref_text` its exact transcript (the base model clones a voice only from both). Code blocks, tables and formulas are not read aloud, only the prose, up to 1200 characters.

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
| Voice is not transcribed | `~/.venvs/tgcode/bin/python` with `mlx_whisper`, and `ffmpeg` on PATH |

## License

MIT
