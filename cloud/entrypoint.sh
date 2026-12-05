#!/bin/sh
# Start a virtual display so Chromium can run headed, because some sites block headless
# Chromium. xvfb-run hangs when it runs as PID 1 in a container, so Xvfb is started directly.
set -e
export DISPLAY=:99
Xvfb "$DISPLAY" -screen 0 1920x1080x24 -nolisten tcp >/dev/null 2>&1 &
for _ in $(seq 1 50); do
  [ -e /tmp/.X11-unix/X99 ] && break
  sleep 0.1
done
exec "$@"
