#!/usr/bin/env bash
# glance installer for macOS.
#
#   ./install.sh             install, pick a model for this Mac, download it
#   ./install.sh --no-model  skip the model download (do it later)
#   ./install.sh --app       also build glance.app and start it at login
#
# Safe to re-run: every step checks before it acts, and an interrupted model
# download resumes where it stopped.
set -euo pipefail
cd "$(dirname "$0")"

NO_MODEL=0
APP=0
for arg in "$@"; do
  case "$arg" in
    --no-model) NO_MODEL=1 ;;
    --app) APP=1 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

say()  { printf '\033[36m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[33mwarning: %s\033[0m\n' "$*"; }

if [ "$(uname -s)" != "Darwin" ]; then
  echo "install.sh is for macOS. On Windows run install.cmd." >&2
  exit 2
fi

# --- 1. uv ------------------------------------------------------------------
if ! command -v uv >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    say "installing uv with Homebrew"
    brew install uv
  else
    echo "uv is not installed. Install it (https://docs.astral.sh/uv/), e.g.:" >&2
    echo "  curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
    echo "then re-run ./install.sh" >&2
    exit 1
  fi
fi
say "$(uv --version)"

# --- 2. Python + dependencies ------------------------------------------------
# hud = the floating panel; sck = ScreenCaptureKit, which keeps the panel out
# of glance's own captures.
say "installing Python and dependencies"
uv sync --python 3.13 --extra hud --extra sck
PY=.venv/bin/python

# --- 3. Ollama (runs the model) ----------------------------------------------
if ! command -v ollama >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    say "installing Ollama with Homebrew"
    brew install ollama
  else
    warn "Ollama is not installed. Get it from https://ollama.com/download, then re-run."
  fi
fi
if command -v ollama >/dev/null 2>&1; then
  if ! curl -fsS --max-time 3 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
    say "starting the Ollama server"
    (ollama serve >/dev/null 2>&1 &)
    sleep 3
  fi
fi

# --- 4. Model sized for this Mac ---------------------------------------------
say "choosing a vision model for this Mac"
"$PY" scripts/pick_model.py --apply
if command -v ollama >/dev/null 2>&1 && [ "$NO_MODEL" -eq 0 ]; then
  MODEL=$("$PY" -c "from glance.config import load_config; print(load_config('config.yaml').provider.model)")
  say "downloading $MODEL"
  for i in 1 2 3 4 5; do
    ollama pull "$MODEL" && break
    warn "download attempt $i failed; retrying (it resumes)"
    sleep 5
  done
fi

# --- 5. Optional: app bundle + login agents ----------------------------------
if [ "$APP" -eq 1 ]; then
  say "building glance.app"
  "$PY" scripts/build_app.py
  "$PY" scripts/launch_agent.py install
  "$PY" scripts/launch_agent.py install --service ollama
fi

# --- 6. Report ---------------------------------------------------------------
say "readiness check"
"$PY" scripts/doctor.py || true
echo
echo "Start glance:   $PY main.py --hud --processor openai"
[ "$APP" -eq 1 ] && echo "            or: open dist/glance.app"
echo "Then grant Screen Recording, Accessibility and Input Monitoring when asked"
echo "(System Settings -> Privacy & Security). See INSTALL.md."
