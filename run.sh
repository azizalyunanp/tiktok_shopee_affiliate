#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

CDP_PORT=9222
PROFILE_DIR="${CHROME_PROFILE_DIR:-$HOME/.local/share/ego-lite/profile}"

if ! curl -sf "http://127.0.0.1:${CDP_PORT}/json/version" >/dev/null 2>&1; then
  CHROME_BIN="$(command -v google-chrome-stable || command -v google-chrome || command -v chromium || true)"
  if [ -z "$CHROME_BIN" ]; then
    echo "Chrome tidak ditemukan. Jalankan Chrome manual dengan --remote-debugging-port=${CDP_PORT}."
  else
    echo "Membuka Chrome dengan CDP port ${CDP_PORT}..."
    nohup "$CHROME_BIN" \
      --user-data-dir="$PROFILE_DIR" \
      --remote-debugging-port="$CDP_PORT" \
      --no-first-run \
      --no-default-browser-check \
      >/dev/null 2>&1 &
    for _ in $(seq 1 15); do
      if curl -sf "http://127.0.0.1:${CDP_PORT}/json/version" >/dev/null 2>&1; then
        break
      fi
      sleep 0.5
    done
  fi
else
  echo "Chrome CDP port ${CDP_PORT} sudah aktif."
fi

pkill -f "main\.py serve" >/dev/null 2>&1 || true
sleep 0.5

if [ -x ".venv/bin/python" ]; then
  exec .venv/bin/python main.py serve
else
  exec python3 main.py serve
fi
