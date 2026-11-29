#!/usr/bin/env bash
# glance installer for macOS (Apple Silicon or Intel, macOS 14+ for the panel).
#
# From the web - needs only Homebrew (https://brew.sh):
#   curl -fsSL https://raw.githubusercontent.com/Kambot12/glance/main/install.sh | bash
#
# From a clone:
#   ./install.sh [--model 2b|4b|8b|30b] [--no-login] [--yes]
#   ./install.sh --update       get the latest glance, keep model and settings
#   ./install.sh --uninstall
#
# It installs Python (through uv) and glance's dependencies, llama.cpp and the
# vision model you pick, locks the model server to this Mac with an API key,
# links glance to it, builds glance.app, starts it at login, and opens it.
# Safe to re-run: every step checks first, and an interrupted download
# resumes where it stopped. Re-running on an existing install keeps the
# model in use unless you choose another.
set -euo pipefail

REPO="Kambot12/glance"
BRANCH="${GLANCE_BRANCH:-main}"
MODEL=""
LOGIN=1
YES=0
UPDATE=0
UNINSTALL=0
while [ $# -gt 0 ]; do
  case "$1" in
    --model) MODEL="${2:-}"; shift ;;
    --no-login) LOGIN=0 ;;
    --yes|-y) YES=1 ;;
    --update) UPDATE=1 ;;
    --uninstall) UNINSTALL=1 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

say()  { printf '\033[36m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[33mwarning: %s\033[0m\n' "$*"; }
# Piped from curl, stdin is this script - questions go to the terminal.
ask()  { local a=""; if [ -r /dev/tty ]; then read -r -p "$1" a < /dev/tty || true; fi; printf '%s' "$a"; }

if [ "$(uname -s)" != "Darwin" ]; then
  echo "install.sh is for macOS. On Windows run install.cmd." >&2
  exit 2
fi

# --- 0. Get the code, when run straight from the web ------------------------
SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || pwd)"
if [ ! -f "$SELF_DIR/main.py" ]; then
  DEST="${GLANCE_DIR:-$HOME/glance}"
  say "downloading glance ($BRANCH) to $DEST"
  if [ -d "$DEST/.git" ]; then
    git -C "$DEST" pull --ff-only
  elif command -v git >/dev/null 2>&1 && git --version >/dev/null 2>&1; then
    git clone --branch "$BRANCH" "https://github.com/$REPO" "$DEST"
  else
    mkdir -p "$DEST"
    curl -fL --retry 5 --progress-bar "https://github.com/$REPO/archive/refs/heads/$BRANCH.tar.gz" \
      | tar -xz -C "$DEST" --strip-components 1
  fi
  args=()
  [ -n "$MODEL" ] && args+=(--model "$MODEL")
  [ "$LOGIN" -eq 0 ] && args+=(--no-login)
  [ "$YES" -eq 1 ] && args+=(--yes)
  [ "$UNINSTALL" -eq 1 ] && args+=(--uninstall)
  exec bash "$DEST/install.sh" "${args[@]+"${args[@]}"}"
fi
cd "$SELF_DIR"
PY=.venv/bin/python

# --- Update: fetch the latest code, then run the new installer unattended ----
if [ "$UPDATE" -eq 1 ]; then
  if [ -d .git ] && command -v git >/dev/null 2>&1; then
    say "updating glance with git pull"
    git pull --ff-only || { echo "git pull failed - commit or stash local changes, then run --update again" >&2; exit 1; }
  else
    say "downloading the latest glance ($BRANCH)"
    # config.yaml, .env, .venv and the models are not in the archive, so they stay.
    curl -fL --retry 5 --progress-bar "https://github.com/$REPO/archive/refs/heads/$BRANCH.tar.gz" \
      | tar -xz -C "$SELF_DIR" --strip-components 1
  fi
  args=(--yes)
  [ "$LOGIN" -eq 0 ] && args+=(--no-login)
  [ -n "$MODEL" ] && args+=(--model "$MODEL")
  exec bash "$SELF_DIR/install.sh" "${args[@]}"
fi

# --- Uninstall ----------------------------------------------------------------
if [ "$UNINSTALL" -eq 1 ]; then
  say "stopping glance and its model server"
  [ -x "$PY" ] && "$PY" scripts/launch_agent.py uninstall || true
  [ -x "$PY" ] && "$PY" scripts/model.py stop || true
  DATA="$HOME/Library/Application Support/glance"
  a=$([ "$YES" -eq 1 ] && echo y || ask "Also delete downloaded models in $DATA? [y/N] ")
  case "$a" in [Yy]*) rm -rf "$DATA"; say "removed $DATA" ;; esac
  echo "glance itself is in $SELF_DIR - delete that folder to finish."
  exit 0
fi

# --- 1. Homebrew, uv ------------------------------------------------------------
if ! command -v brew >/dev/null 2>&1; then
  echo "Homebrew is needed (it installs llama.cpp, which runs the model)." >&2
  echo "Install it from https://brew.sh, then run this installer again." >&2
  exit 1
fi
command -v uv >/dev/null 2>&1 || { say "installing uv"; brew install uv; }
say "$(uv --version)"

# --- 2. Python + dependencies -------------------------------------------------
# hud = the floating panel; sck = ScreenCaptureKit, which keeps the panel out
# of glance's own captures.
say "installing Python and glance's dependencies"
for i in 1 2 3 4 5; do
  uv sync --python 3.13 --extra hud --extra sck && break
  [ "$i" -eq 5 ] && { echo "dependency install failed; run the installer again" >&2; exit 1; }
  warn "attempt $i failed; retrying"; sleep $((3 * i))
done

# --- 3. The model --------------------------------------------------------------
# Check the machine (CPU, RAM, graphics), recommend a size, show them all,
# and let the user choose. Enter takes the recommendation on a fresh install
# and keeps the model already in use on a re-run or update.
if [ -z "$MODEL" ]; then
  REC=$("$PY" -c "from glance.hardware import detect, recommend; print(recommend(detect()).tier.short)")
  CUR=$("$PY" -c "from glance.local_model import State; s = State.load(); print(s.model.split(':')[-1] if s else '')")
  DEFAULT="${CUR:-$REC}"
  say "checking this Mac"
  "$PY" scripts/model.py list; echo
  if [ "$YES" -eq 1 ]; then MODEL="$DEFAULT"; else
    if [ -n "$CUR" ]; then ENTER="press Enter to keep $CUR"; else ENTER="press Enter for $REC"; fi
    while [ -z "$MODEL" ]; do
      a=$(ask "Which model? Type 2b, 4b, 8b or 30b, or $ENTER: " | tr 'A-Z' 'a-z')
      if [ -z "$a" ] && [ -n "$CUR" ]; then MODEL="$CUR"; break; fi
      a="${a:-$REC}"
      # too_big prints how much it needs and how much there is, or nothing
      too_big=$("$PY" -c "
import sys
from glance.hardware import detect, recommend, tier
try:
    t = tier(sys.argv[1])
except ValueError:
    print('unknown'); raise SystemExit
r = recommend(detect())
if t.peak_gb > r.budget_gb:
    print(f'{t.peak_gb} {r.budget_gb:.1f}')" "$a")
      if [ "$too_big" = "unknown" ]; then warn "'$a' is not one of: 2b, 4b, 8b, 30b"; continue; fi
      if [ -n "$too_big" ]; then
        set -- $too_big
        sure=$(ask "$a needs about $1 GB and this Mac has room for about $2 GB - it will be very slow. Use it anyway? [y/N] ")
        case "$sure" in [Yy]*) ;; *) continue ;; esac
      fi
      MODEL="$a"
    done
  fi
fi
say "installing the $MODEL model, llama.cpp, and locking the server to this Mac"
"$PY" scripts/model.py install "$MODEL"

# --- 4. glance.app, at login -------------------------------------------------------
# The bundle gives glance its own identity, so Screen Recording is granted to
# glance rather than to whichever terminal started it.
if ! xcode-select -p >/dev/null 2>&1; then
  warn "Xcode Command Line Tools are needed to build glance.app; a dialog will offer them."
  xcode-select --install || true
  echo "When that install finishes, run this installer again." >&2
  exit 1
fi
say "building glance.app"
"$PY" scripts/build_app.py
if [ "$LOGIN" -eq 1 ]; then
  "$PY" scripts/launch_agent.py install
else
  open dist/glance.app
fi

echo
printf '\033[32m%s\033[0m\n' "glance is running - the panel is at the top of the screen."
echo "  Cmd+Shift+1 summarize   Cmd+Shift+2 solve   Cmd+Shift+3 explain code"
echo "  Cmd+Shift+4 dashboard   Cmd+Shift+0 pause   Cmd+Shift+. show/hide panel"
echo "  Cmd+Shift+, click-through (clicks go to the window underneath)"
echo
echo "macOS will ask for Screen Recording, Accessibility and Input Monitoring:"
echo "allow glance in each, then quit it from the menu bar and open it again."
echo
echo "Models:  .venv/bin/python scripts/model.py list | use 8b | status"
echo "Update:  ./install.sh --update   (in $SELF_DIR)"
echo "Remove:  ./install.sh --uninstall"
