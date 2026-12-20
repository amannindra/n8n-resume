#!/bin/sh
set -eu
W=${SCREEN_W:-1280}; H=${SCREEN_H:-800}
workers=${BROWSER_WORKERS:-5}
case "$workers" in [1-5]) ;; *) echo "BROWSER_WORKERS must be 1-5" >&2; exit 1 ;; esac

python3 -m http.server 8765 --bind 127.0.0.1 --directory /app/mock_site >/dev/null 2>&1 &
start_browser() (
  export DISPLAY=:$((99 + $1))
  vnc=$((5900 + $1))
  Xvfb "$DISPLAY" -screen 0 "${W}x${H}x24" -nolisten tcp &
  until xdotool getdisplaygeometry >/dev/null 2>&1; do sleep 0.2; done
  openbox &
  x11vnc -display "$DISPLAY" -rfbport "$vnc" -localhost -nopw -forever -shared -quiet &
  websockify --web /usr/share/novnc "$((6080 + $1))" "localhost:$vnc" &
  # Unique profiles prevent Chromium forwarding requests to a different display.
  chromium --no-sandbox --test-type --user-data-dir="/tmp/profile-$1" --no-first-run --disable-dev-shm-usage \
    --window-position=0,0 --window-size="$W,$H" "${START_URL:-about:blank}" &
)
i=0
while [ "$i" -lt "$workers" ]; do
  start_browser "$i" &
  i=$((i + 1))
done
# Wait for all Chromium windows before making any queued work available.
i=0
while [ "$i" -lt "$workers" ]; do
  until DISPLAY=:$((99 + i)) xdotool search --onlyvisible --class chromium >/dev/null 2>&1; do sleep 0.3; done
  i=$((i + 1))
done
cd /app
exec python3 -m uvicorn api.main:app --host 0.0.0.0 --port 8000 --log-level warning
