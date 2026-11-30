#!/usr/bin/env bash
# The sh -c '…' "$1" calls below hand paths to a shell run as the user; the
# single quotes are what keeps them from being expanded by root's shell.
# shellcheck disable=SC2016
#
# Updates picframe3 for one user, started from the settings page.
#
#   update-helper <user>             the update itself, run as root by
#                                    picframe3-update@<user>.service
#   update-helper --recover <user>   run as the frame's user before every start
#                                    of the frame: put the old version back
#                                    after an update that was cut off
#
# Why root: since April 2026 Raspberry Pi OS no longer gives the first user
# sudo without a password, so an update started from a web page cannot borrow
# the owner's sudo. The frame's user may start this one unit
# (65-picframe3-update.rules) and nothing else; what the unit does is fixed in
# this root-owned file.
#
# The rule that keeps that safe: root never runs code, and never writes a
# file, that the frame's user can change. Anything in the home directory --
# the venv, the config, the status file, the log -- is touched only as the
# user, through runuser. What root installs (system packages, the service
# unit, the polkit rules, this helper) comes from the source it has just
# downloaded from GitHub into a folder only root can write, and is installed
# by that download's own system_files.py, run with the system's Python.
#
# With a safety net around it:
#
#   1. checks that the screen is connected and that there is room on the card
#   2. downloads the source from GitHub
#   3. keeps a copy of the installed version (the venv), of the config and of
#      the system files
#   4. system packages, then the Python packages into the venv, then the
#      system files, then restarts the frame
#   5. waits for the new version to come up and stay up
#   6. if any of that fails, or the update is stopped halfway, puts all three
#      copies back and starts the old version again
#
# --recover is run by the frame's own unit before every start (ExecStartPre).
# It only acts when an update was cut off with no helper left to clean up:
# status "running", a copy still there, and no update unit at work. It can put
# the venv and the config back; the system files stay as the cut-off update
# left them, which an older version starts with just as well.
#
# Installed by `picframe3 setup` as /usr/local/lib/picframe3/update-helper.
#
# The whole script is one function, called on the last line. The update
# re-installs this very file, and bash reads a script as it goes: without the
# function a rewrite in the middle would leave bash reading the new file from
# the old file's position.

main() {
  set -uo pipefail
  export PYTHONIOENCODING=utf-8 LC_ALL=C.UTF-8
  umask 022

  if [ "${1:-}" = "--recover" ]; then
    settings "${2:-$(id -un)}" || return 1
    recover
    return $?
  fi
  settings "${1:-}" || return 1

  as_user mkdir -p "$STATE" || return 1
  as_user sh -c '[ -f "$1" ] && mv -f "$1" "$1.1"; : > "$1"' sh "$LOG"
  # Everything printed from here on goes into the user's log, written by the
  # user: root never opens a file in the home directory. A dead log writer
  # (see interrupted) must cost a line of log, never the helper itself.
  #
  # Caught rather than ignored: an ignored SIGPIPE would be inherited by
  # everything started from here (apt, dpkg's scripts, pip), and a caught one
  # goes back to normal in them.
  trap : PIPE
  trap 'cleanup_work' EXIT
  open_log

  STARTED="$(date +%s)"
  FROM="$(version_of)"
  TO=""
  CHANGED=0
  echo "picframe3 update started $(date '+%Y-%m-%d %H:%M:%S') for $USER_NAME, installed: ${FROM:-unknown}"
  status running "Getting ready"

  # -- 1. can it be done at all? -------------------------------------------
  # Asked before anything is touched, so a frame that cannot be updated from
  # the page stays exactly as it was and says why.
  if [ -z "$FROM" ]; then
    status failed "picframe3 is not installed in the usual place, so the button cannot update it. Run the update over SSH. Nothing was changed."
    return 1
  fi
  # A frame whose television is off (and has dropped its HDMI connection)
  # keeps running, but a freshly started one finds no screen and stops. Both
  # the new version and the old one would then fail to start.
  if ! screen_connected; then
    status failed "The screen seems to be switched off or unplugged. Switch it on and try again. Nothing was changed."
    return 1
  fi
  local need avail
  need="$(as_user du -sk "$VENV" 2>/dev/null | cut -f1)"
  avail="$(as_user df -Pk "$(dirname "$VENV")" 2>/dev/null | awk 'NR==2 {print $4}')"
  if [ -n "$need" ] && [ -n "$avail" ] && [ "$avail" -lt $((need + 300000)) ]; then
    echo "free: ${avail} kB, needed: $((need + 300000)) kB"
    status failed "There is not enough free space on the card for a safe update. Nothing was changed."
    return 1
  fi

  # From here on a stop (the unit's timeout, a shutdown) must not leave half
  # an update behind.
  trap interrupted TERM INT HUP

  # -- 2. the source ---------------------------------------------------------
  status running "Step 1 of 5: downloading the new version"
  WORK="$(mktemp -d "$TMP_BASE/picframe3-update.XXXXXX")" || {
    status failed "Could not prepare the update. Nothing was changed."; return 1; }
  chmod 0755 "$WORK"
  # Unpacked by root as root's: no owner or permission from the archive is
  # kept, so nothing in the tree root installs from is writable by anyone else.
  if ! curl -fsSL --proto =https --proto-redir =https --retry 3 --max-time 300 \
         "$ARCHIVE" -o "$WORK/source.tar.gz" \
     || ! mkdir "$WORK/root" \
     || ! tar xzf "$WORK/source.tar.gz" -C "$WORK/root" --no-same-owner --no-same-permissions; then
    status failed "Could not download the update. Is the frame online? Nothing was changed."
    return 1
  fi
  chmod 0644 "$WORK/source.tar.gz"
  SRC="$(find "$WORK/root" -maxdepth 2 -name pyproject.toml -print -quit)"
  SRC="${SRC%/pyproject.toml}"
  if [ -z "$SRC" ] || [ ! -f "$SRC/packaging/install.sh" ] || [ ! -f "$SRC/src/picframe3/system_files.py" ]; then
    status failed "The download is not a picframe3 this button can install. Run the update over SSH. Nothing was changed."
    return 1
  fi
  # pip builds in the source folder, so it gets a copy of its own, unpacked
  # by the user into the user's folder. Root's copy stays root's.
  if ! USER_WORK="$(as_user mktemp -d "$STATE/work.XXXXXX")" \
     || ! as_user tar xzf "$WORK/source.tar.gz" -C "$USER_WORK"; then
    status failed "Could not unpack the update. Nothing was changed."
    return 1
  fi
  USER_SRC="$(dirname "$(as_user find "$USER_WORK" -maxdepth 2 -name pyproject.toml -print -quit)")"

  # -- 3. copies of what works -------------------------------------------------
  status running "Keeping a copy of the current version"
  as_user rm -rf "$BACKUP" "$VENV.failed"
  if ! as_user cp -a "$VENV" "$BACKUP"; then
    as_user rm -rf "$BACKUP"
    status failed "Could not keep a copy of the current version, so the update was not started. Nothing was changed."
    return 1
  fi
  as_user rm -f "$CONFIG_BACKUP"
  as_user sh -c '[ ! -f "$1" ] || cp -p "$1" "$2"' sh "$CONFIG" "$CONFIG_BACKUP"
  # The old version's "I am running" note must not be taken for the new one's.
  as_user rm -f "$STATE/running"
  CHANGED=1

  # -- 4. the update itself ------------------------------------------------------
  status running "Step 2 of 5: system packages"
  echo
  if ! env HOME=/root PICFRAME_ONLY=packages bash "$SRC/packaging/install.sh" </dev/null; then
    roll_back "The system packages could not be installed"
    return 1
  fi

  status running "Step 3 of 5: the new version (this takes a few minutes)"
  echo
  echo "installing the Python packages…"
  if ! as_user "$VENV/bin/pip" install --progress-bar off --upgrade pip wheel \
     || ! as_user "$VENV/bin/pip" install --progress-bar off --upgrade "${USER_SRC}[all]"; then
    echo "pip stopped with an error."
    roll_back "The new version could not be installed"
    return 1
  fi
  TO="$(version_of)"
  echo "installed: ${TO:-unknown}"

  status running "Step 4 of 5: the service and its permissions"
  if ! python3 -I "$SRC/src/picframe3/system_files.py" install \
         --packaging "$SRC/packaging" --user "$USER_NAME" --venv-bin "$VENV/bin" \
         --root "$SYSROOT" --backup "$WORK/system-files"; then
    roll_back "The service files could not be written"
    return 1
  fi
  reload_system

  status running "Step 5 of 5: restarting the frame"
  local restarts
  restarts="$(unit_value NRestarts)"
  systemctl reset-failed "$SERVICE" 2>/dev/null || true
  systemctl restart "$SERVICE" || true

  # -- 5. is it really running? ----------------------------------------------
  if wait_until_running "$TO" "$restarts"; then
    trap - TERM INT HUP
    as_user rm -rf "$BACKUP" "$CONFIG_BACKUP"
    if [ "$TO" = "$FROM" ]; then
      status "done" "The frame already had the newest version."
    else
      status "done" "Updated."
    fi
    echo "done $(date '+%Y-%m-%d %H:%M:%S')"
    return 0
  fi
  echo "The new version did not come up and stay up."
  roll_back "The new version did not start properly"
  return 1
}

settings() {
  USER_NAME="$1"
  # The unit's instance name, and nothing else, says whose frame this is.
  case "$USER_NAME" in
    ''|*[!a-z0-9_-]*|-*) echo "update-helper: not a user name: '$USER_NAME'" >&2; return 1 ;;
  esac
  USER_HOME="${PICFRAME_UPDATE_HOME:-$(getent passwd "$USER_NAME" | cut -d: -f6)}"
  if [ -z "$USER_HOME" ] || [ ! -d "$USER_HOME" ]; then
    echo "update-helper: no home directory for $USER_NAME" >&2
    return 1
  fi
  STATE="$USER_HOME/.local/share/picframe3/update"
  VENV="$USER_HOME/.local/share/picframe3/venv"
  CONFIG="$USER_HOME/.config/picframe3/config.yaml"
  SERVICE="picframe3@$USER_NAME.service"
  UPDATE_UNIT="picframe3-update@$USER_NAME.service"
  ARCHIVE="https://github.com/sapnho/Digital-Picture-Frame-Pi-2026/archive/refs/heads/main.tar.gz"
  BACKUP="$VENV.previous"
  CONFIG_BACKUP="$STATE/config.yaml.before-update"
  LOG="$STATE/update.log"
  # How long a new version may take to come up (a first start on a big
  # library upgrades its index), and how long it must then stay up. The
  # PICFRAME_UPDATE_* settings are for the tests.
  WAIT="${PICFRAME_UPDATE_WAIT:-600}"
  SETTLE="${PICFRAME_UPDATE_SETTLE:-20}"
  POLL="${PICFRAME_UPDATE_POLL:-3}"
  DRM="${PICFRAME_UPDATE_DRM:-/sys/class/drm}"
  SYSROOT="${PICFRAME_UPDATE_SYSROOT:-/}"
  TMP_BASE="${PICFRAME_UPDATE_TMP:-/var/tmp}"
  FROM=""
  TO=""
  WORK=""
  USER_WORK=""
  LOG_WRITER=""
  STARTED="$(date +%s)"
}

# Run something as the frame's user. Root does every single thing in the home
# directory through this; run by the user itself (--recover, the tests) it is
# just the command.
as_user() {
  if [ "$(id -u)" -eq 0 ] && [ "$USER_NAME" != "root" ]; then
    runuser -u "$USER_NAME" -- env HOME="$USER_HOME" PATH="$PATH" \
      LC_ALL=C.UTF-8 PYTHONIOENCODING=utf-8 "$@"
  else
    env HOME="$USER_HOME" "$@"
  fi
}

open_log() {
  exec > >(as_user sh -c 'exec cat >> "$1"' sh "$LOG") 2>&1
  LOG_WRITER=$!
}

# Called by the EXIT trap in main.
# shellcheck disable=SC2329
cleanup_work() {
  [ -n "${USER_WORK:-}" ] && as_user rm -rf "$USER_WORK"
  [ -n "${WORK:-}" ] && rm -rf "$WORK"
  # Let the log writer finish before the unit ends and systemd clears up
  # what is left of it, or the last lines ("done …") never reach the file.
  if [ -n "${LOG_WRITER:-}" ]; then
    exec >&- 2>&-
    wait "$LOG_WRITER" 2>/dev/null
  fi
  return 0
}

# The installed version, as `picframe3 --version` says it: "3.18.1". The venv
# is the user's, so it is asked as the user.
version_of() {
  as_user "$VENV/bin/picframe3" --version 2>/dev/null | awk '{print $NF}' | tr -cd '0-9A-Za-z.+-'
}

# Whether the kernel sees a connected screen. A Pi with no DRM at all (an
# unusual setup) is not held up by this.
screen_connected() {
  local found=0 status_file
  for status_file in "$DRM"/card*-*/status; do
    [ -e "$status_file" ] || continue
    found=1
    [ "$(cat "$status_file" 2>/dev/null)" = "connected" ] && return 0
  done
  [ "$found" -eq 0 ]
}

unit_value() {
  systemctl show -p "$1" --value "$SERVICE" 2>/dev/null || true
}

# systemd re-reads the units, udev the rules. polkit notices its own.
reload_system() {
  systemctl daemon-reload 2>/dev/null || true
  if command -v udevadm >/dev/null; then
    udevadm control --reload 2>/dev/null || true
  fi
}

# Wait for the frame to say "this version is running" (it writes that once it
# has its screen and its playlist) and then make sure it is still the same
# process $SETTLE seconds later. A frame that is still starting -- the same
# process, not restarting -- is given up to $WAIT seconds; one that keeps
# restarting, or that systemd has given up on, has failed.
#
# $2 is systemd's count of automatic restarts from before the frame was
# restarted. An explicit restart may or may not reset that count, so two more
# than before, or two since a reset, both mean a frame that keeps crashing.
wait_until_running() {
  local want="$1" restarts_before="${2:-0}" deadline marker version pid main state now down=0
  deadline=$(( $(date +%s) + WAIT ))
  case "$restarts_before" in ''|*[!0-9]*) restarts_before=0 ;; esac
  while [ "$(date +%s)" -lt "$deadline" ]; do
    marker="$(as_user timeout 5 head -c 200 "$STATE/running" 2>/dev/null || true)"
    version="${marker%% *}"
    pid="${marker##* }"
    pid="${pid//[!0-9]/}"
    main="$(unit_value MainPID)"
    if [ -n "$want" ] && [ "$version" = "$want" ] && [ -n "$pid" ] \
       && [ "$pid" = "$main" ] && [ "$main" != "0" ]; then
      sleep "$SETTLE"
      if [ "$(unit_value ActiveState)" = "active" ] && [ "$(unit_value MainPID)" = "$main" ]; then
        echo "picframe3 $want is running (pid $main)"
        return 0
      fi
      echo "picframe3 $want started but did not stay up"
      return 1
    fi
    now="$(unit_value NRestarts)"
    case "$now" in ''|*[!0-9]*) now=0 ;; esac
    if [ "$now" -ge 2 ] && { [ "$now" -lt "$restarts_before" ] \
         || [ "$now" -ge $((restarts_before + 2)) ]; }; then
      echo "picframe3 ${want:-?} keeps restarting"
      return 1
    fi
    state="$(unit_value ActiveState)"
    case "$state" in
      failed|inactive) down=$((down + 1)) ;;
      *) down=0 ;;
    esac
    if [ "$down" -ge 3 ]; then
      echo "picframe3 is not running ($state)"
      return 1
    fi
    sleep "$POLL"
  done
  echo "picframe3 ${want:-?} did not report itself running within $WAIT seconds"
  return 1
}

# Put the copies in the home directory back without ever leaving no venv at
# all: the broken one is moved aside first and deleted only once the copy is
# in its place. Run as the user, by root or by --recover alike.
restore_home() {
  as_user sh -c '
    venv="$1"; backup="$2"; config="$3"; config_backup="$4"
    if [ -d "$backup" ]; then
      rm -rf "$venv.failed"
      if [ -e "$venv" ]; then mv "$venv" "$venv.failed" || exit 1; fi
      mv "$backup" "$venv" || exit 1
      rm -rf "$venv.failed"
    fi
    if [ -f "$config_backup" ]; then
      cp -p "$config_backup" "$config" && rm -f "$config_backup"
    fi
    exit 0
  ' sh "$VENV" "$BACKUP" "$CONFIG" "$CONFIG_BACKUP"
}

# Put the copies back and start the old version again. $2 = "quick" when the
# update is being stopped: no waiting then, the unit has seconds left.
roll_back() {
  local reason="$1" how="${2:-}" restarts
  trap - TERM INT HUP
  status running "Going back to ${FROM:-the previous version}"
  echo "rolling back to ${FROM:-the previous version}"
  systemctl stop "$SERVICE" 2>/dev/null || true
  if ! restore_home; then
    status failed "$reason, and the previous version could not be put back. Please run the update over SSH."
    return 1
  fi
  if [ -f "$WORK/system-files/manifest.json" ]; then
    python3 -I "$SRC/src/picframe3/system_files.py" restore \
      --backup "$WORK/system-files" --root "$SYSROOT" \
      || echo "the previous system files could not all be put back"
    reload_system
  fi
  as_user rm -f "$STATE/running"
  restarts="$(unit_value NRestarts)"
  systemctl reset-failed "$SERVICE" 2>/dev/null || true
  systemctl start "$SERVICE" || true
  if [ "$how" = "quick" ]; then
    status failed "$reason, so the frame went back to ${FROM:-the previous version}. Nothing of yours was lost."
    return 0
  fi
  if wait_until_running "$FROM" "$restarts"; then
    status failed "$reason, so the frame went back to ${FROM:-the previous version}. Nothing of yours was lost."
    return 0
  fi
  status failed "$reason. The frame went back to ${FROM:-the previous version}, but that did not start either. Check that the screen is on, then restart the Pi."
  return 1
}

# The unit's timeout, a shutdown or Ctrl-C while the update runs. Called by
# the trap in main, which shellcheck cannot see.
# shellcheck disable=SC2329
interrupted() {
  trap - TERM INT HUP
  # systemd stops a unit by signalling every process in it at once, the log
  # writer included, so the log has to be opened again before going back.
  open_log
  echo "stopped while updating"
  if [ "${CHANGED:-0}" -eq 1 ]; then
    roll_back "The update was stopped before it finished" quick
  else
    status failed "The update was stopped before it started. Nothing was changed."
  fi
  exit 1
}

# Run by the frame's own unit before every start, as the frame's user. Quiet
# and quick: it only acts when an update was cut off with nobody left to
# clean up.
recover() {
  local state active
  [ -f "$STATE/status.json" ] || return 0
  state="$(sed -n 's/.*"state": "\([a-z_]*\)".*/\1/p' "$STATE/status.json")"
  [ "$state" = "running" ] || return 0
  [ -d "$BACKUP" ] || return 0
  active="$(systemctl show -p ActiveState --value "$UPDATE_UNIT" 2>/dev/null || true)"
  case "$active" in
    active|activating|deactivating|reloading) return 0 ;;
  esac
  FROM="$(sed -n 's/.*"from": "\([^"]*\)".*/\1/p' "$STATE/status.json")"
  STARTED="$(sed -n 's/.*"started": \([0-9]*\).*/\1/p' "$STATE/status.json")"
  TO=""
  echo "picframe3: the last update was cut off; putting ${FROM:-the previous version} back"
  {
    echo
    echo "$(date '+%Y-%m-%d %H:%M:%S') the update was cut off; putting ${FROM:-the previous version} back"
  } >>"$LOG" 2>/dev/null
  if restore_home; then
    status failed "The last update was cut off, probably by a restart or a power cut, so the frame went back to ${FROM:-the previous version}. Nothing of yours was lost."
  else
    status failed "The last update was cut off, probably by a restart or a power cut, and the previous version could not be put back. Please run the update over SSH."
  fi
  return 0
}

# Write the status file the settings page reads, as the user and atomically,
# so the page never reads half a file. The messages are this script's own;
# the versions are reduced to version characters by version_of.
status() {
  local state="$1" message="$2"
  message="${message//\\/}"
  message="${message//\"/}"
  printf '{"state": "%s", "from": "%s", "to": "%s", "started": %s, "updated": %s, "message": "%s"}\n' \
    "$state" "$FROM" "$TO" "${STARTED:-0}" "$(date +%s)" "$message" \
    | as_user sh -c 'cat > "$1.tmp" && mv -f "$1.tmp" "$1"' sh "$STATE/status.json"
}

main "$@"; exit $?
