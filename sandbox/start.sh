#!/bin/sh
# Xvfb + openbox + Chromium, viewable via noVNC (container port 6080)
set -e
W=${SCREEN_W:-1280}; H=${SCREEN_H:-800}
Xvfb :99 -screen 0 ${W}x${H}x24 -nolisten tcp &
until xdotool getdisplaygeometry >/dev/null 2>&1; do sleep 0.2; done
openbox &
x11vnc -display :99 -localhost -nopw -forever -shared -quiet &   # reachable only via websockify below
websockify --web /usr/share/novnc 6080 localhost:5900 &
python3 -m http.server 8765 --bind 127.0.0.1 --directory /app/mock_site >/dev/null 2>&1 &
# --no-sandbox: Chromium's own sandbox needs privileges we deliberately drop; the container is the boundary
chromium --no-sandbox --test-type --user-data-dir=/tmp/profile --no-first-run --disable-dev-shm-usage \
  --window-position=0,0 --window-size=$W,$H "${START_URL:-about:blank}" &
# task API for n8n; 0.0.0.0 inside the container, published on the Mac's 127.0.0.1 only (see compose)
cd /app && python3 -m uvicorn api.main:app --host 0.0.0.0 --port 8000 --log-level warning &
wait
