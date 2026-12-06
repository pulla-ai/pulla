#!/bin/sh
# Pulla unified cloud-computer entrypoint:
# Xvfb :99 (1280x720x24) -> session D-Bus -> Openbox window manager -> x11vnc (localhost:5900).
# Runs cleanly as non-root (--user uid:gid) inside the per-account container,
# and cleans up stale sockets left behind across `docker stop` / `docker start`.
set -eu

export DISPLAY="${DISPLAY:-:99}"
export HOME="${HOME:-/tmp/pulla-home}"
export TZ="${TZ:-Asia/Shanghai}"
mkdir -p "$HOME" /tmp/pulla

x_num="${DISPLAY#:}"
x_num="${x_num%%.*}"
x_socket="/tmp/.X11-unix/X${x_num}"

if ! pgrep -x Xvfb >/dev/null 2>&1 || ! xdpyinfo -display "$DISPLAY" >/dev/null 2>&1; then
  pkill -x Xvfb >/dev/null 2>&1 || true
  rm -f "/tmp/.X${x_num}-lock" "$x_socket" 2>/dev/null || true
  Xvfb "$DISPLAY" -screen 0 1280x720x24 -nolisten tcp >/tmp/pulla/xvfb.log 2>&1 &
  i=0
  while ! xdpyinfo -display "$DISPLAY" >/dev/null 2>&1 && [ "$i" -lt 50 ]; do
    i=$((i + 1))
    sleep 0.1
  done
  if ! xdpyinfo -display "$DISPLAY" >/dev/null 2>&1; then
    echo "Xvfb failed to start on $DISPLAY" >&2
    cat /tmp/pulla/xvfb.log >&2 || true
  fi
fi

if ! pgrep -x dbus-daemon >/dev/null 2>&1 || [ ! -S /tmp/pulla/bus ]; then
  rm -f /tmp/pulla/bus /tmp/pulla/dbus-session.address 2>/dev/null || true
  uid="$(id -u)"
  gid="$(id -g)"
  nss_lib=""
  if ! getent passwd "$uid" >/dev/null 2>&1; then
    nss_lib="$(find /usr/lib -name libnss_wrapper.so 2>/dev/null | head -n 1 || true)"
    if [ -n "$nss_lib" ]; then
      grep -v '^pulla:' /etc/passwd > /tmp/pulla/passwd || true
      printf 'pulla:x:%s:%s:Pulla User:%s:/bin/sh\n' "$uid" "$gid" "$HOME" >> /tmp/pulla/passwd
      grep -v '^pulla:' /etc/group > /tmp/pulla/group || true
      printf 'pulla:x:%s:pulla\n' "$gid" >> /tmp/pulla/group
    fi
  fi
  if [ -n "$nss_lib" ]; then
    if NSS_WRAPPER_PASSWD=/tmp/pulla/passwd NSS_WRAPPER_GROUP=/tmp/pulla/group LD_PRELOAD="$nss_lib" \
       dbus-daemon --session --fork --nopidfile --address=unix:path=/tmp/pulla/bus >/tmp/pulla/dbus.log 2>&1; then
      echo "unix:path=/tmp/pulla/bus" > /tmp/pulla/dbus-session.address
    fi
  elif dbus-daemon --session --fork --nopidfile --address=unix:path=/tmp/pulla/bus >/tmp/pulla/dbus.log 2>&1; then
    echo "unix:path=/tmp/pulla/bus" > /tmp/pulla/dbus-session.address
  fi
fi
if [ -s /tmp/pulla/dbus-session.address ]; then
  DBUS_SESSION_BUS_ADDRESS="$(cat /tmp/pulla/dbus-session.address)"
  export DBUS_SESSION_BUS_ADDRESS
fi

if xdpyinfo -display "$DISPLAY" >/dev/null 2>&1 && ! pgrep -x openbox >/dev/null 2>&1; then
  openbox --config-file /opt/pulla/openbox/rc.xml >/tmp/pulla/openbox.log 2>&1 &
  i=0
  while [ "$i" -lt 50 ]; do
    i=$((i + 1))
    xprop -root _NET_SUPPORTING_WM_CHECK 2>/dev/null | grep -q 'window id' && break
    sleep 0.1
  done
fi

if xdpyinfo -display "$DISPLAY" >/dev/null 2>&1 && ! pgrep -x x11vnc >/dev/null 2>&1 && command -v x11vnc >/dev/null 2>&1; then
  x11vnc -display "$DISPLAY" -localhost -rfbport 5900 -nopw -forever -shared -noshm -quiet -bg -o /tmp/pulla/x11vnc.log >/dev/null 2>&1 || true
fi

exec "$@"
