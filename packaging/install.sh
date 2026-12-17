#!/usr/bin/env bash
#
# picframe3 installer for Raspberry Pi OS (Bookworm / Trixie, 64-bit).
#
#   curl -fsSL https://raw.githubusercontent.com/sapnho/Digital-Picture-Frame-Pi-2026/main/packaging/install.sh | bash
#
# Or, from an unpacked source tree:   bash packaging/install.sh
#
# Safe to re-run: it upgrades in place, never overwrites your configuration,
# and asks nothing it can work out for itself. Re-running IS the update: it
# notices an existing install, keeps your answers, upgrades the code and
# restarts the frame if it was running.
#
#   PICFRAME_YES=1    take every default; never ask (unattended installs)
#   PICFRAME_SETUP=1  on an update, ask the setup questions again anyway
#   PICFRAME_ONLY=packages
#                     only step 1, the system packages, then stop. The
#                     settings page's Update button runs it this way, as
#                     root, and does the rest itself.
#   PICFRAME_LOCALES="sv_SE da_DK"
#                     date languages to build besides the one in the config
#                     (nothing else is built). Only the frame's dates use
#                     them; the system and this installer stay English.

set -euo pipefail

# picframe3's own output is UTF-8.  On a Pi whose locale is not (a Spanish
# install hands Python a latin-1 stdout), printing a dash aborted setup with
# a UnicodeEncodeError, so say so once here for every Python we start.
export PYTHONIOENCODING=utf-8

VENV="${PICFRAME_VENV:-$HOME/.local/share/picframe3/venv}"
CONFIG="${PICFRAME_CONFIG:-$HOME/.config/picframe3/config.yaml}"
SHIM="/usr/local/bin/picframe3"
RUN_USER="${SUDO_USER:-${USER:-$(id -un)}}"

bold()  { printf '\033[1m%s\033[0m\n' "$*"; }
step()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok()    { printf '   \033[32m✓\033[0m %s\n' "$*"; }
warn()  { printf '   \033[33m!\033[0m %s\n' "$*"; }
die()   { printf '\033[31m✗ %s\033[0m\n' "$*" >&2; exit 1; }

# Everything the slow steps print goes here rather than to the screen; the
# screen gets one line per step that says what is happening. Kept when the
# install fails, so the full story is there to read.
LOGFILE="$(mktemp "${TMPDIR:-/tmp}/picframe3-install.XXXXXX")"
INSTALL_OK=0

clock() { printf '%d:%02d' $(( $1 / 60 )) $(( $1 % 60 )); }

# What the step in progress is busy with right now, from its own output:
# "Collecting Pillow", "Unpacking libegl1", "Get:12 http://deb.debian.org …".
activity() {
  tail -n 30 "$LOGFILE" 2>/dev/null \
    | grep -E '^ *(Collecting|Downloading|Building|Installing|Get:[0-9]+|Unpacking|Setting up|Selecting|Processing)' \
    | tail -n 1 | sed 's/^ *//' | tr -s ' ' | cut -c1-48 || true
}

# Run one slow step and show that it is moving. The installer used to go
# quiet for minutes at a time (apt, pip, rebuilding the date languages), and
# silence on a Pi is what makes people reach for Ctrl-C. On a terminal this is
# one line that counts up and names what the step is on; anywhere else -- the
# settings page's Update button keeps a log -- a line every 30 seconds.
run_step() {
  local label="$1" start=$SECONDS elapsed shown=0 pid code=0 line cols now first
  shift
  echo "== $label" >>"$LOGFILE"
  first=$(( $(wc -l <"$LOGFILE") + 1 ))
  "$@" >>"$LOGFILE" 2>&1 &
  pid=$!
  cols="$(tput cols 2>/dev/null || echo 80)"
  [ "$cols" -gt 20 ] 2>/dev/null || cols=80
  while kill -0 "$pid" 2>/dev/null; do
    elapsed=$(( SECONDS - start ))
    if [ -t 1 ]; then
      line="   $label… $(clock "$elapsed")"
      now="$(activity)"
      [ -n "$now" ] && line="$line  · $now"
      printf '\r\033[K%s' "${line:0:$((cols - 1))}"
    elif [ $(( elapsed - shown )) -ge 30 ]; then
      shown=$elapsed
      echo "   $label… still working ($(clock "$elapsed"))"
    fi
    sleep 1
  done
  if wait "$pid"; then code=0; else code=$?; fi
  [ -t 1 ] && printf '\r\033[K'
  if [ "$code" -eq 0 ]; then
    ok "$label ($(clock $(( SECONDS - start ))))"
  else
    warn "$label stopped with an error after $(clock $(( SECONDS - start ))). Its last lines:"
    tail -n "+$first" "$LOGFILE" | tail -n 15 | sed 's/^/      /'
  fi
  return "$code"
}

# Normally run as the ordinary user, escalating with sudo where needed. Running
# the whole thing as root also works (some people do), in which case sudo is
# simply not used.
ONLY_PACKAGES=""
[ "${PICFRAME_ONLY:-}" = "packages" ] && ONLY_PACKAGES=1
if [ "$(id -u)" -eq 0 ]; then
  SUDO=""
  [ -z "${SUDO_USER:-}" ] && [ -z "$ONLY_PACKAGES" ] \
    && warn "running as root; the frame will run as root too"
elif command -v sudo >/dev/null; then
  SUDO="sudo"
else
  die "sudo is not installed and you are not root"
fi

REPO="${PICFRAME_REPO:-sapnho/Digital-Picture-Frame-Pi-2026}"
BRANCH="${PICFRAME_BRANCH:-main}"
ARCHIVE="${PICFRAME_ARCHIVE:-https://github.com/$REPO/archive/refs/heads/$BRANCH.tar.gz}"

# Where does the source come from? Three cases, in order:
#
#   tree      this script sits inside an unpacked source tree (a clone, a
#             release tarball) -- install that
#   explicit  PICFRAME_SOURCE names a path or a pip requirement
#   download  everything else, which crucially includes `curl … | bash`:
#             piped from the web there IS no script on disk and no source
#             tree, so fetch the repository itself
#
# BASH_SOURCE must be checked for being a real FILE. Piped into bash it is
# unset, `dirname` of nothing is ".", and a naive check then probes the
# user's home directory for a pyproject.toml that has nothing to do with us.
HERE=""
if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
  HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi
if [ -n "$HERE" ] && [ -f "$HERE/../pyproject.toml" ]; then
  MODE="tree"
  SOURCE="$(cd "$HERE/.." && pwd)"
  SOURCE_DESC="this source tree ($SOURCE)"
elif [ -n "${PICFRAME_SOURCE:-}" ]; then
  MODE="explicit"
  SOURCE="$PICFRAME_SOURCE"
  SOURCE_DESC="$SOURCE"
else
  MODE="download"
  SOURCE=""
  SOURCE_DESC="$REPO ($BRANCH)"
fi

WORKDIR=""
# The EXIT trap runs last, so whatever it returns becomes the script's exit
# status.  In tree mode WORKDIR is empty, the test is false, and without the
# explicit `return 0` a completely successful install ended with `exit 1`.
cleanup() {
  [ -n "$WORKDIR" ] && rm -rf "$WORKDIR"
  [ -n "${SUDO_KEEPALIVE:-}" ] && kill "$SUDO_KEEPALIVE" 2>/dev/null
  if [ "$INSTALL_OK" -eq 1 ]; then
    rm -f "$LOGFILE"
  elif [ -s "$LOGFILE" ]; then
    printf '\n   Everything the installer did is in %s\n' "$LOGFILE" >&2
  fi
  return 0
}
trap cleanup EXIT

# Is this an update?  An existing venv with a working picframe3 in it is the
# honest test -- not the config file, which survives an uninstall.
UPDATE=0
OLD_VERSION=""
WAS_RUNNING=0
# Not in packages-only mode: that runs as root for the Update button, and
# root must not run anything out of a venv.
if [ -z "$ONLY_PACKAGES" ] && [ -x "$VENV/bin/picframe3" ] && OLD_VERSION="$("$VENV/bin/picframe3" --version 2>/dev/null)"; then
  UPDATE=1
  if command -v systemctl >/dev/null && \
     systemctl is-active --quiet "picframe3@$RUN_USER" 2>/dev/null; then
    WAS_RUNNING=1
  fi
fi

if [ -n "$ONLY_PACKAGES" ]; then
  bold "picframe3 system packages"
elif [ "$UPDATE" -eq 1 ]; then
  bold "picframe3 updater"
  echo "   installed  $OLD_VERSION"
  echo "   updating from $SOURCE_DESC"
else
  bold "picframe3 installer"
  echo "   installing $SOURCE_DESC"
fi
[ -z "$ONLY_PACKAGES" ] && echo "   for user   $RUN_USER"
echo
# The first minutes print almost nothing: apt refreshes its package lists and
# installs quietly, and on a fresh Pi that alone can take several minutes. A
# user reported exactly that silence as "did it freeze?", so say it up front.
echo "   The whole install can take several minutes on a Pi. Each slow step"
echo "   shows what it is doing and how long it has been at it."

# The password, once, before anything starts. It used to be asked in the
# middle of step 1, right under "this can take a few minutes with no further
# output", which looked exactly like a hang.
if [ -n "$SUDO" ] && ! sudo -n true 2>/dev/null; then
  echo
  echo "   picframe3 needs your password once, for the system packages and the"
  echo "   frame's service. (Nothing appears while you type; that is normal.)"
  sudo -v || die "sudo did not accept the password"
fi
# ...and kept fresh, so a slow pip on a Pi 4 never ends in a second prompt
# halfway through.
SUDO_KEEPALIVE=""
if [ -n "$SUDO" ]; then
  ( while kill -0 "$$" 2>/dev/null; do sudo -n true 2>/dev/null; sleep 50; done ) &
  SUDO_KEEPALIVE=$!
fi

# ---------------------------------------------------------------- 1. packages
step "1/6  System packages"
# Deliberately short. There is no compositor, no X server and no SDL here:
# the frame renders through EGL onto DRM/KMS by itself.
#
# The split matters. Without something in REQUIRED the install cannot finish
# at all -- `python3 -m venv` aborts without a word, or the frame comes up and
# finds no EGL -- so a missing one is fatal here, named, rather than a warning
# followed by a crash three steps later. Everything in OPTIONAL costs a
# feature and nothing else, and `picframe3 doctor` names each of them again.
#
# python3-dev and gcc are in REQUIRED because evdev (keyboard and touch, part
# of the `all` extra) is a C extension that PyPI ships as source only: with no
# compiler `pip install` stops halfway through with a compiler error, which is
# a dead end for anyone who did not expect to be compiling anything.
REQUIRED_PACKAGES=(
  python3-venv python3-dev gcc              # the venv, and evdev's C extension
  libegl1 libgles2 libgbm1 libdrm2          # the graphics path
)
OPTIONAL_PACKAGES=(
  fonts-dejavu-core libraqm0                # captions, incl. shaped scripts
  fonts-noto-core fonts-noto-cjk            # glyphs for Thai, Indic, Chinese, Japanese, Korean
  python3-gi gir1.2-glib-2.0                # GStreamer bindings…
  gir1.2-gst-plugins-base-1.0
  gstreamer1.0-plugins-base gstreamer1.0-plugins-good
  gstreamer1.0-libav gstreamer1.0-alsa      # …and video playback
  locales                                   # dates in the owner's language
  polkitd                                   # lets the frame mend Wi-Fi and power off
)
PACKAGES=("${REQUIRED_PACKAGES[@]}" "${OPTIONAL_PACKAGES[@]}")
if command -v apt-get >/dev/null; then
  # An earlier install that was stopped in the middle (a power cut, an update
  # that ran out of time) leaves dpkg half-way, and apt then refuses every
  # install until it is finished. Finishing it first costs nothing otherwise.
  run_step "finishing any interrupted package installs" $SUDO dpkg --configure -a \
    || warn "dpkg reported a problem; apt will say more below"
  run_step "refreshing the package lists" $SUDO apt-get update \
    || die "apt could not refresh its package lists. Is the Pi online? Try again in a minute."
  if run_step "installing ${#PACKAGES[@]} system packages" \
       $SUDO apt-get install -y --no-install-recommends "${PACKAGES[@]}"; then
    :
  else
    # Package names drift between Debian releases. Rather than fail the whole
    # install because one name changed, take them one at a time and say which
    # ones this release does not have.
    warn "installing one at a time to find out which name this release uses"
    MISSING=()
    for pkg in "${PACKAGES[@]}"; do
      echo "      $pkg"
      $SUDO apt-get install -y --no-install-recommends "$pkg" </dev/null >>"$LOGFILE" 2>&1 \
        || MISSING+=("$pkg")
    done
    MISSING_REQUIRED=()
    MISSING_OPTIONAL=()
    for pkg in ${MISSING[@]+"${MISSING[@]}"}; do
      case " ${REQUIRED_PACKAGES[*]} " in
        *" $pkg "*) MISSING_REQUIRED+=("$pkg") ;;
        *)          MISSING_OPTIONAL+=("$pkg") ;;
      esac
    done
    if [ ${#MISSING_REQUIRED[@]} -ne 0 ]; then
      die "these packages are needed and apt could not install them: ${MISSING_REQUIRED[*]}
   Try 'sudo apt-get update' and then 'sudo apt-get install ${MISSING_REQUIRED[*]}'
   to see what apt says about them, then run this installer again."
    fi
    if [ ${#MISSING_OPTIONAL[@]} -eq 0 ]; then
      ok "${#PACKAGES[@]} packages present"
    else
      warn "not available here: ${MISSING_OPTIONAL[*]}"
      warn "these cost a feature each (video, shaped captions); the frame itself"
      warn "will run. 'picframe3 doctor' names them again with what they do."
    fi
  fi
else
  warn "no apt-get here; install the equivalents yourself:"
  warn "${PACKAGES[*]}"
fi

if [ -n "$ONLY_PACKAGES" ]; then
  INSTALL_OK=1
  exit 0
fi

# ------------------------------------------------------------------ 2. groups
step "2/6  Permissions"
# video + render: the DRM device.  input: keyboard and touchscreen, which are
# read straight from evdev because there is no display server to do it for us.
# The tick has to depend on the result. Printed unconditionally it told the
# owner the permissions were in place while the frame went on to fail with
# "permission denied" on /dev/dri/card0 and nothing to connect the two.
#
# Already a member (every update after the first install): say so, and do
# not tell the owner to reboot for nothing.
IN_GROUPS=" $(id -nG "$RUN_USER" 2>/dev/null) "
if [[ "$IN_GROUPS" == *" video "* && "$IN_GROUPS" == *" render "* \
      && "$IN_GROUPS" == *" input "* ]]; then
  ok "$RUN_USER is in video, render and input"
elif $SUDO usermod -aG video,render,input "$RUN_USER" 2>/dev/null; then
  ok "$RUN_USER is in video, render and input"
  warn "group membership only takes effect after a reboot (or a fresh login)"
else
  warn "could not add $RUN_USER to video, render and input"
  warn "run: sudo usermod -aG video,render,input $RUN_USER   — then reboot"
fi

# -------------------------------------------------------------------- 3. venv
step "3/6  picframe3"
if [ "$MODE" = "download" ]; then
  WORKDIR="$(mktemp -d)"
  echo "   fetching ${REPO}…"
  if curl -fsSL "$ARCHIVE" 2>/dev/null | tar xz -C "$WORKDIR" 2>/dev/null && \
     [ -n "$(find "$WORKDIR" -maxdepth 2 -name pyproject.toml -print -quit)" ]; then
    SOURCE="$(dirname "$(find "$WORKDIR" -maxdepth 2 -name pyproject.toml -print -quit)")"
  elif command -v git >/dev/null && \
       git clone --depth 1 --branch "$BRANCH" "https://github.com/$REPO.git" \
         "$WORKDIR/src" >/dev/null 2>&1; then
    SOURCE="$WORKDIR/src"
  else
    die "could not download $REPO. Check the network, or download the source and run packaging/install.sh from inside it."
  fi
  ok "source downloaded"
fi

mkdir -p "$(dirname "$VENV")"
# A venv is a handful of symlinks into one particular /usr/bin/python3.N plus a
# site-packages full of that ABI's compiled extensions. An OS upgrade
# (Bookworm -> Trixie moves 3.11 to 3.13) leaves the symlink pointing at an
# interpreter that may still exist and still start, while every .so under
# site-packages is for the version that has gone -- so the venv looks healthy
# to `[ -x ]` and the next pip call dies with a bare traceback under `set -e`.
# Asking the interpreter to import something is the cheapest honest test.
if [ -n "$VENV" ] && [ -e "$VENV/bin/python" ] && \
   ! "$VENV/bin/python" -c "import sys" >/dev/null 2>&1; then
  warn "the existing virtual environment no longer runs (usually an OS or"
  warn "Python upgrade); rebuilding it from scratch. Your configuration,"
  warn "pictures and index are elsewhere and are not touched."
  rm -rf "${VENV:?}"
fi
# --system-site-packages so the apt PyGObject (and so GStreamer) is visible.
# Building PyGObject inside a venv needs a toolchain and several minutes.
if [ ! -x "$VENV/bin/python" ]; then
  python3 -c "import ensurepip, venv" >/dev/null 2>&1 \
    || die "python3 cannot create virtual environments here. Install python3-venv: sudo apt-get install python3-venv"
  python3 -m venv --system-site-packages "$VENV" \
    || die "could not create the virtual environment at $VENV"
fi
# Shown, not swallowed. These three calls download and (for evdev) compile;
# on a Pi that is minutes of apparent silence, and silence is what makes
# someone reach for Ctrl-C. --progress-bar off keeps the log readable when it
# is not a terminal, which is every unattended and piped install.
run_step "updating pip" "$VENV/bin/pip" install --progress-bar off --upgrade pip wheel \
  || die "pip could not update itself. Is the Pi online?"
if [ -d "$SOURCE" ]; then
  TARGET="${SOURCE}[all]"
else
  TARGET="$SOURCE"
fi
run_step "installing picframe3 and its Python packages" \
  "$VENV/bin/pip" install --progress-bar off --upgrade "$TARGET" \
  || die "installing the Python packages failed; the last lines are above."
$SUDO ln -sfn "$VENV/bin/picframe3" "$SHIM"
ok "$("$VENV/bin/picframe3" --version) installed, 'picframe3' on your PATH"

# ------------------------------------------------------------------- 4. setup
if [ "$UPDATE" -eq 1 ] && [ -z "${PICFRAME_SETUP:-}" ]; then
  step "4/6  Keeping your settings"
  # An update must not re-interrogate someone who already answered. --yes
  # here reads the existing config, writes it straight back, and refreshes the
  # systemd unit so a renamed option or a moved venv takes effect.
  run_step "refreshing the service, permissions and date languages" \
    "$SHIM" --config "$CONFIG" setup --yes --venv-bin "$VENV/bin" \
    || die "setup stopped with an error; the last lines are above."
  ok "$CONFIG untouched"
  echo "   Run 'picframe3 setup' to change any of your answers."
elif [ -n "${PICFRAME_YES:-}" ]; then
  step "4/6  Setting it up"
  "$SHIM" --config "$CONFIG" setup --yes --venv-bin "$VENV/bin"
elif [ -r /dev/tty ]; then
  step "4/6  Setting it up"
  # Piped from the web, stdin is this script — so hand the wizard the
  # terminal explicitly, or it would see no tty and silently take every
  # default, which is not an install anyone asked for.
  "$SHIM" --config "$CONFIG" setup --venv-bin "$VENV/bin" < /dev/tty
else
  step "4/6  Setting it up"
  "$SHIM" --config "$CONFIG" setup --yes --venv-bin "$VENV/bin"
fi

# ----------------------------------------------------------------- 5. restart
step "5/6  The running frame"
if [ "$WAS_RUNNING" -eq 1 ]; then
  # It was running the old code a moment ago, and nothing picks up new Python
  # without a restart -- otherwise the owner upgrades and sees no change.
  echo "   restarting the frame…"
  $SUDO systemctl restart "picframe3@$RUN_USER"
  sleep 2
  if systemctl is-active --quiet "picframe3@$RUN_USER"; then
    ok "restarted picframe3@$RUN_USER"
  else
    warn "it did not come back up — journalctl -u picframe3@$RUN_USER -n 40"
  fi
elif [ "$UPDATE" -eq 1 ]; then
  ok "not running; start it with: sudo systemctl start picframe3@$RUN_USER"
else
  ok "nothing to restart yet"
fi

# ------------------------------------------------------------------- 6. check
step "6/6  Checking"
"$SHIM" --config "$CONFIG" doctor || true

echo
NEW_VERSION="$("$VENV/bin/picframe3" --version 2>/dev/null || echo picframe3)"
INSTALL_OK=1
if [ "$UPDATE" -eq 1 ]; then
  bold "Updated: $OLD_VERSION → $NEW_VERSION"
else
  bold "Installed: $NEW_VERSION"
fi
cat <<NEXT

   picframe3 scan                    index your pictures
   sudo systemctl start picframe3@$RUN_USER
   journalctl -u picframe3@$RUN_USER -f    watch what it is doing

   Re-run this installer any time to update.
   picframe3 setup       change the answers
   picframe3 uninstall   stop and remove the service (keeps your pictures)

NEXT
