#!/bin/bash
# Патчит Antigravity (CLI, desktop, IDE) после обновлений.
# Запуск вручную:  ~/Projects/antigravity-patcher/patch-after-update.sh
#
# Что делает:
#   1. подтягивает свежие сигнатуры из репозитория патчера (git pull);
#   2. мягко закрывает запущенные Antigravity-приложения (без них файлы блокируются);
#   3. запускает agy-manager patch (уже пропатченное пропускает — безопасно звать всегда);
#   4. показывает итоговый статус.
# Выход: 0 — всё пропатчено, 1 — что-то не удалось.

set -u

REPO="$HOME/Projects/antigravity-patcher"
LOG_TAG="[agy]"

say() { echo "$LOG_TAG $*"; }

fail() { echo "$LOG_TAG ERROR: $*" >&2; exit 1; }

# --- 1. Свежая версия патчера -------------------------------------------
if [ ! -f "$REPO/manager.py" ]; then
  fail "нет $REPO/manager.py — склонировать: git clone https://github.com/QNIX-Dev/eligibility-antigravity-patcher.git $REPO"
fi
if git -C "$REPO" pull --ff-only >/dev/null 2>&1; then
  say "сигнатуры патчера обновлены (git pull)"
else
  say "git pull не удался (офлайн?) — патчу текущей версией"
fi

# --- 2. Закрыть приложения, если запущены -------------------------------
running=()
pgrep -qx "Antigravity"       && running+=("Antigravity")
pgrep -qx "Antigravity IDE"   && running+=("Antigravity IDE")

if [ ${#running[@]} -gt 0 ]; then
  for app in "${running[@]}"; do
    say "закрываю $app ..."
    osascript -e "tell application \"$app\" to quit" >/dev/null 2>&1 || true
  done
  # ждём до 10 секунд
  for _ in $(seq 1 10); do
    pgrep -qx "Antigravity" || pgrep -qx "Antigravity IDE" || break
    sleep 1
  done
  if pgrep -qx "Antigravity" || pgrep -qx "Antigravity IDE"; then
    fail "Antigravity не закрылся сам — закрой вручную (Cmd+Q) и запусти снова"
  fi
  say "приложения закрыты"
fi

# --- 3. Патч -------------------------------------------------------------
say "запускаю patch..."
cd "$REPO" || fail "не зайти в $REPO"
python3 manager.py --macos-disable-library-validation patch || fail "patch завершился с ошибкой, см. вывод выше"

# --- 4. Статус ------------------------------------------------------------
echo
python3 manager.py status
say "готово."
