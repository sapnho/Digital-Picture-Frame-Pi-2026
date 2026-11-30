#!/usr/bin/env bash
#
# Updates picframe3 for one user, started from the settings page.
#
#   update-helper <user>             the update itself
#   update-helper --recover <user>   put the old version back after an update
#                                    that was cut off (a power cut, a reboot)
#
# The update is run by picframe3-update@<user>.service, as that user, outside
# the frame's own service -- the update restarts the frame, and a frame cannot
# survive restarting itself. 65-picframe3-update.rules lets the frame's user
# start that one unit and nothing else.
#
# It does what the owner would do over SSH, with a safety net around it:
#
#   1. checks that sudo works without a password, that the screen is
#      connected and that there is room on the card
#   2. keeps a copy of the installed version (the venv) and of the config
#   3. runs the installer from GitHub, exactly as `curl … | bash` does
#   4. waits for the new version to come up and stay up
#   5. if any of that fails, or the update is stopped halfway, puts the copy
#      back, lets the old version reinstall its own system files, and starts it
#
# --recover is run by the frame's own unit before every start (ExecStartPre).
# It only acts when an update was cut off with no helper left to clean up:
# status "running", a copy still there, and no update unit at work.
#
# What it is doing goes into ~/.local/share/picframe3/update/status.json, which
# the settings page reads; everything the installer prints goes into
# update.log next to it.
#
# Installed by `picframe3 setup` as /usr/local/lib/picframe3/update-helper.
#
# The whole script is one function, called on the last line. The installer it
# runs re-installs this very file (setup refreshes it), and bash reads a script
# as it goes: without the function a rewrite in the middle would leave bash
# reading the new file from the old file's position.

main() {
  set -uo pipefail
  export PYTHONIOENCODING=utf-8 LC_ALL=C.UTF-8

  if [ "${1:-}" = "--recover" ]; then
    settings "${2:-$(id -un)}"
    recover
    return $?
  fi
  settings "${1:-$(id -un)}"

  mkdir -p "$STATE" || return 1
  [ -f "$LOG" ] && mv -f "$LOG" "$LOG.1"
  exec >>"$LOG" 2>&1

  STARTED="$(date +%s)"
  FROM="$(version_of)"
  TO=""
  CHANGED=0
  echo "picframe3 update started $(date '+%Y-%m-%d %H:%M:%S') for $USER_NAME, installed: ${FROM:-unknown}"
  status running "Getting ready"

  # -- 1. can it be done at all? -------------------------------------------
  # Everything here is asked before anything is touched, so a frame that
  # cannot be updated from the page stays exactly as it was and says why.
  #
  # The installer needs sudo (system packages, the service unit).
  if ! sudo -n true 2>/dev/null; then
    echo "sudo asks for a password here; the update has to be run over SSH."
    status failed "This frame needs your password for updates, so the button cannot do it. Run the update over SSH. Nothing was changed."
    return 1
  fi
  if [ ! -x "$VENV/bin/picframe3" ]; then
    status failed "picframe3 is not installed in the usual place, so the button cannot update it. Run the update over SSH. Nothing was changed."
    return 1
  fi
  # A frame whose television is off (and has dropped its HDMI connection)
  # keeps running, but a freshly started one finds no screen and stops. Both
  # the new version and the old one would then fail to start, so wait for
  # the screen rather than find that out halfway.
  if ! screen_connected; then
    status failed "The screen seems to be switched off or unplugged. Switch it on and try again. Nothing was changed."
    return 1
  fi
  local need avail
  need="$(du -sk "$VENV" 2>/dev/null | cut -f1)"
  avail="$(df -Pk "$(dirname "$VENV")" 2>/dev/null | awk 'NR==2 {print $4}')"
  if [ -n "$need" ] && [ -n "$avail" ] && [ "$avail" -lt $((need + 300000)) ]; then
    echo "free: ${avail} kB, needed: $((need + 300000)) kB"
    status failed "There is not enough free space on the card for a safe update. Nothing was changed."
    return 1
  fi

  # From here on a stop (the unit's timeout, a shutdown) must not leave half
  # an update behind.
  trap interrupted TERM INT HUP

  # -- 2. the installer -------------------------------------------------------
  # In the frame's own folder, not in /tmp: anyone on the Pi can write to
  # /tmp, and the installer looks one folder up from itself for a source
  # tree to install.
  WORK="$(mktemp -d "$STATE/work.XXXXXX")" || {
    status failed "Could not prepare the update. Nothing was changed."; return 1; }
  trap 'rm -rf "$WORK"' EXIT
  if ! curl -fsSL --retry 3 --max-time 120 "$INSTALLER_URL" -o "$WORK/install.sh" \
     || ! [ -s "$WORK/install.sh" ]; then
    status failed "Could not download the update. Is the frame online? Nothing was changed."
    return 1
  fi

  # -- 3. a copy of what works ------------------------------------------------
  status running "Keeping a copy of the current version"
  rm -rf "$BACKUP" "$VENV.failed"
  if ! cp -a "$VENV" "$BACKUP"; then
    rm -rf "$BACKUP"
    status failed "Could not keep a copy of the current version, so the update was not started. Nothing was changed."
    return 1
  fi
  rm -f "$CONFIG_BACKUP"
  [ -f "$CONFIG" ] && cp -p "$CONFIG" "$CONFIG_BACKUP"
  # The old version's "I am running" note must not be taken for the new one's.
  rm -f "$STATE/running"
  CHANGED=1

  # -- 4. the update itself ---------------------------------------------------
  status running "Installing the new version (this takes a few minutes)"
  RESTARTS_BEFORE="$(unit_value NRestarts)"
  echo
  # Fed on stdin, exactly as `curl … | bash`: the installer then fetches the
  # source from GitHub itself rather than looking around the disk for one.
  #
  # In the background, so that the settings page can be told which of the
  # installer's six steps it is on while it works.
  local seen="" step code
  PICFRAME_YES=1 bash -s < "$WORK/install.sh" &
  INSTALLER=$!
  while kill -0 "$INSTALLER" 2>/dev/null; do
    step="$(installer_step)"
    if [ -n "$step" ] && [ "$step" != "$seen" ]; then
      seen="$step"
      status running "Installing the new version, $step"
    fi
    sleep "$POLL"
  done
  if wait "$INSTALLER"; then code=0; else code=$?; fi
  INSTALLER=""
  if [ "$code" -ne 0 ]; then
    echo
    echo "The installer stopped with an error."
    roll_back "The installer stopped with an error"
    return 1
  fi
  TO="$(version_of)"
  echo
  echo "installed: ${TO:-unknown}"

  # -- 5. is it really running? ----------------------------------------------
  status running "Waiting for the frame to start"
  if wait_until_running "$TO" "$RESTARTS_BEFORE"; then
    trap - TERM INT HUP
    rm -rf "$BACKUP" "$CONFIG_BACKUP"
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
  STATE="$HOME/.local/share/picframe3/update"
  VENV="$HOME/.local/share/picframe3/venv"
  CONFIG="$HOME/.config/picframe3/config.yaml"
  SERVICE="picframe3@$USER_NAME.service"
  UPDATE_UNIT="picframe3-update@$USER_NAME.service"
  INSTALLER_URL="https://raw.githubusercontent.com/sapnho/Digital-Picture-Frame-Pi-2026/main/packaging/install.sh"
  BACKUP="$VENV.previous"
  CONFIG_BACKUP="$STATE/config.yaml.before-update"
  LOG="$STATE/update.log"
  # How long a new version may take to come up (a first start on a big
  # library upgrades its index), and how long it must then stay up. Only the
  # tests change these.
  WAIT="${PICFRAME_UPDATE_WAIT:-600}"
  SETTLE="${PICFRAME_UPDATE_SETTLE:-20}"
  POLL="${PICFRAME_UPDATE_POLL:-3}"
  DRM="${PICFRAME_UPDATE_DRM:-/sys/class/drm}"
  FROM=""
  TO=""
  INSTALLER=""
  STARTED="$(date +%s)"
}

# Which of its six steps the installer has reached, from its own headings
# ("3/6  picframe3"), as the page should say it: "step 3 of 6: picframe3".
installer_step() {
  sed 's/\x1b\[[0-9;]*m//g' "$LOG" 2>/dev/null \
    | grep -oE '^[1-6]/6  [A-Za-z0-9 ]+' | tail -n 1 \
    | sed -E 's#^([1-6])/6  (.*)#step \1 of 6: \2#' || true
}

# The installed version, as `picframe3 --version` says it: "3.17.0".
version_of() {
  "$VENV/bin/picframe3" --version 2>/dev/null | awk '{print $NF}' | tr -cd '0-9A-Za-z.+-'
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
    marker="$(cat "$STATE/running" 2>/dev/null || true)"
    version="${marker%% *}"
    pid="${marker##* }"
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

# Put the copy back without ever leaving no venv at all: the broken one is
# moved aside first and deleted only once the copy is in its place.
restore_files() {
  if [ -d "$BACKUP" ]; then
    rm -rf "$VENV.failed"
    if [ -e "$VENV" ]; then
      mv "$VENV" "$VENV.failed" || return 1
    fi
    mv "$BACKUP" "$VENV" || return 1
    rm -rf "$VENV.failed"
  fi
  if [ -f "$CONFIG_BACKUP" ]; then
    cp -p "$CONFIG_BACKUP" "$CONFIG" && rm -f "$CONFIG_BACKUP"
  fi
  return 0
}

# Put the copy back and start the old version again. $2 = "quick" when the
# update is being stopped: no waiting then, the unit has seconds left.
roll_back() {
  local reason="$1" how="${2:-}"
  trap - TERM INT HUP
  status running "Going back to ${FROM:-the previous version}"
  echo "rolling back to ${FROM:-the previous version}"
  sudo -n systemctl stop "$SERVICE" || true
  if ! restore_files; then
    status failed "$reason, and the previous version could not be put back. Please run the update over SSH."
    return 1
  fi
  # The new version's setup has already rewritten the service unit, the
  # permission rules and this helper. The old version writes its own back.
  if [ "$how" != "quick" ]; then
    "$VENV/bin/picframe3" --config "$CONFIG" setup --yes --venv-bin "$VENV/bin" \
      </dev/null >/dev/null 2>&1 || echo "the old version's setup did not finish"
  fi
  rm -f "$STATE/running"
  local restarts
  restarts="$(unit_value NRestarts)"
  sudo -n systemctl reset-failed "$SERVICE" 2>/dev/null || true
  sudo -n systemctl start "$SERVICE" || true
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
  [ -n "${INSTALLER:-}" ] && kill "$INSTALLER" 2>/dev/null
  echo "stopped while updating"
  if [ "${CHANGED:-0}" -eq 1 ]; then
    roll_back "The update was stopped before it finished" quick
  else
    status failed "The update was stopped before it started. Nothing was changed."
  fi
  exit 1
}

# Run by the frame's own unit before every start. Quiet and quick: it only
# acts when an update was cut off with nobody left to clean up.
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
  if restore_files; then
    status failed "The last update was cut off, probably by a restart or a power cut, so the frame went back to ${FROM:-the previous version}. Nothing of yours was lost."
  else
    status failed "The last update was cut off, probably by a restart or a power cut, and the previous version could not be put back. Please run the update over SSH."
  fi
  return 0
}

# Write the status file the settings page reads. Atomic, so the page never
# reads half a file. The messages are this script's own; the versions are
# reduced to version characters by version_of.
status() {
  local state="$1" message="$2" tmp="$STATE/status.json.tmp"
  message="${message//\\/}"
  message="${message//\"/}"
  printf '{"state": "%s", "from": "%s", "to": "%s", "started": %s, "updated": %s, "message": "%s"}\n' \
    "$state" "$FROM" "$TO" "${STARTED:-0}" "$(date +%s)" "$message" > "$tmp" \
    && mv -f "$tmp" "$STATE/status.json"
}

main "$@"; exit $?
