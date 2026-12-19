#!/bin/bash
# tgcode — установка: плагин в конфиг OpenCode + launchd-агент демона.
#   bash install/install.sh
# Токен бота не хранится в репозитории: его спрашивают один раз и кладут в
# ~/.config/tgcode/bot.env (права 600) — либо задайте TGCODE_BOT_TOKEN в окружении.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
STATE="${TGCODE_HOME:-$HOME/.config/tgcode}"
LABEL="com.tgcode.mirror"
AGENTS="$HOME/Library/LaunchAgents"

mkdir -p "$STATE" "$AGENTS"

# 1) Токен бота
has_token() { grep -qs '^TG_TOKEN=' "$1"; }
if [ -z "${TGCODE_BOT_TOKEN:-}" ] && ! has_token "$STATE/bot.env"; then
  printf 'Токен бота Telegram (у @BotFather): '
  read -r tok
  umask 077
  printf 'TG_TOKEN=%s\n' "$tok" > "$STATE/bot.env"
  umask 022
  echo "Токен сохранён в $STATE/bot.env"
fi

# 2) Плагин в opencode.json (глобальный конфиг OpenCode)
python3 - "$REPO" <<'PY'
import json, pathlib, sys
repo = sys.argv[1]
path = pathlib.Path.home() / ".config/opencode/opencode.json"
path.parent.mkdir(parents=True, exist_ok=True)
try:
    cfg = json.loads(path.read_text())
except (OSError, ValueError):
    cfg = {}
plugins = cfg.setdefault("plugins", [])
entry = repo + "/plugin"
if not any((p if isinstance(p, str) else p.get("package")) == entry for p in plugins):
    plugins.append(entry)
path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
print("плагин зарегистрирован:", entry)
PY

# 3) launchd-агент демона
sed -e "s|__REPO__|$REPO|g" -e "s|__HOME__|$HOME|g" "$REPO/install/$LABEL.plist.template" > "$AGENTS/$LABEL.plist"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$AGENTS/$LABEL.plist"
echo "демон запущен: $LABEL"

cat <<EOF

Готово. Дальше в Telegram:
  1. Создайте супергруппу с включёнными темами (Topics).
  2. Добавьте бота и сделайте его администратором с правом «Управление темами».
  3. Напишите в группе /start — группа привяжется, а вы станете владельцем.

Логи демона: $STATE/daemon.log
EOF
