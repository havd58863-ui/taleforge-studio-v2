#!/usr/bin/env bash
# Colab setup + fast restart.
#
#   !bash scripts/colab_bootstrap.sh setup   # first run, or after system changes
#   !bash scripts/colab_bootstrap.sh start   # every new Colab runtime
#
# Python stays on Colab's fast local disk (/content). Only durable artefacts
# live on Google Drive: archives, model weights, studio projects, outputs and
# JSON backups. Never put a virtualenv on Drive (thousands of tiny files cause
# Input/output errors and slow imports).
set -euo pipefail

MODE="${1:-setup}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DRIVE_HOME="/content/drive/MyDrive/TaleForge_Books"
if [ ! -d /content/drive/MyDrive ]; then
  echo "Google Drive is not mounted; using a local persistent folder instead." >&2
  echo "Mount it first for real persistence: from google.colab import drive; drive.mount('/content/drive')" >&2
  DRIVE_HOME="/content/.taleforge-persist"
fi
PERSIST="${TALEFORGE_HOME:-$DRIVE_HOME}"
RUNTIME_VENV="${TALEFORGE_VENV:-/content/taleforge-venv}"
CACHE_ROOT="${TALEFORGE_CACHE:-/content/.cache/taleforge}"
SECRET_KEY_FILE="$PERSIST/secrets/secret_key"

# Keep Flask session signing material on the persistent private drive.
umask 077
mkdir -p "$PERSIST/secrets"
if [ -n "${SECRET_KEY:-}" ] && [ "${#SECRET_KEY}" -ge 32 ] && [ "$SECRET_KEY" != "dev-secret-key" ]; then
  printf '%s' "$SECRET_KEY" > "$SECRET_KEY_FILE"
elif [ ! -s "$SECRET_KEY_FILE" ] || [ "$(wc -c < "$SECRET_KEY_FILE")" -lt 32 ]; then
  python -c 'import secrets; print(secrets.token_urlsafe(48))' > "$SECRET_KEY_FILE"
fi
chmod 600 "$SECRET_KEY_FILE"

mkdir -p "$PERSIST"/{archives,models/ollama,models/comfyui/checkpoints,models/comfyui/loras,models/huggingface,models/loras,studio,studio_jobs,output,backups,private/private_cache,private/datasets,private/generated,private/references,vector_store,tools,prefect}
mkdir -p "$RUNTIME_VENV" "$CACHE_ROOT/pip" "$CACHE_ROOT/tmp"

ENV_FILE="$PERSIST/env.sh"
cat > "$ENV_FILE" <<ENV
export TALEFORGE_HOME="$PERSIST"
export TALEFORGE_VENV="$RUNTIME_VENV"
export APP_ENV=production
export SESSION_COOKIE_SECURE=0
export STUDIO_DIR="$PERSIST/studio"
export STUDIO_JOB_DIR="$PERSIST/studio_jobs"
export STUDIO_BACKUP_DIR="$PERSIST/backups"
export OUTPUT_DIR="$PERSIST/output"
export DATABASE_URL="sqlite:///$PERSIST/taleforge.db"
export DATASET_DIR="$PERSIST/private/datasets"
export GENERATED_DIR="$PERSIST/private/generated"
export REFERENCE_DIR="$PERSIST/private/references"
export VECTOR_DB_PATH="$PERSIST/vector_store/faiss.index"
export VECTOR_METADATA_PATH="$PERSIST/vector_store/metadata.json"
export OLLAMA_MODELS="$PERSIST/models/ollama"
export COMFYUI_MODELS="$PERSIST/models/comfyui"
export LORA_DIR="$PERSIST/models/loras"
export HF_HOME="$PERSIST/models/huggingface"
export PRIVATE_DATA_DIR="$PERSIST/private"
export PREFECT_HOME="$PERSIST/prefect"
export PREFECT_API_URL="http://127.0.0.1:4200/api"
export TALEFORGE_ORCHESTRATION="auto"
export PIP_CACHE_DIR="$CACHE_ROOT/pip"
export TMPDIR="$CACHE_ROOT/tmp"
export PATH="$RUNTIME_VENV/bin:\$PATH"
ENV
# Read the persistent key in this shell and store a safely quoted export.
# The key is never printed or committed to the public repository.
SECRET_KEY_VALUE="$(cat "$SECRET_KEY_FILE")"
if [ "${#SECRET_KEY_VALUE}" -lt 32 ] || [ "$SECRET_KEY_VALUE" = "dev-secret-key" ]; then
  echo "Persistent production signing key is missing or invalid." >&2
  exit 1
fi
printf 'export SECRET_KEY=%q\n' "$SECRET_KEY_VALUE" >> "$ENV_FILE"
export SECRET_KEY="$SECRET_KEY_VALUE"
unset SECRET_KEY_VALUE
chmod 600 "$ENV_FILE"
# shellcheck disable=SC1090
source "$ENV_FILE"

ensure_system_tools() {
  MISSING=0
  for tool in gs pdffonts qpdf java curl unzip; do
    command -v "$tool" >/dev/null 2>&1 || MISSING=1
  done
  if [ "$MISSING" -eq 1 ]; then
    echo "Installing PDF, archive and Java validation tools for this Colab runtime…"
    SUDO=""
    [ "$(id -u)" -ne 0 ] && SUDO="sudo"
    $SUDO apt-get update -qq
    $SUDO apt-get install -y -qq ghostscript poppler-utils qpdf default-jre-headless curl unzip
  fi
}

ensure_epubcheck() {
  VERSION="5.4.0"
  EXPECTED_SHA256="33350c61038e71dfb3d45a76aed04bf5481e6d5500cb780f6e98db8bbd15a28c"
  TOOLS_DIR="$PERSIST/tools"
  DEST="$TOOLS_DIR/epubcheck-$VERSION"
  ARCHIVE="$TOOLS_DIR/epubcheck-$VERSION.zip"
  mkdir -p "$DEST"
  JAR="$(find "$DEST" -type f -name 'epubcheck.jar' -print -quit 2>/dev/null || true)"
  if [ -z "$JAR" ]; then
    echo "Installing official W3C EPUBCheck $VERSION…"
    curl -fL "https://github.com/w3c/epubcheck/releases/download/v$VERSION/epubcheck-$VERSION.zip" -o "$ARCHIVE"
    echo "$EXPECTED_SHA256  $ARCHIVE" | sha256sum -c -
    unzip -oq "$ARCHIVE" -d "$DEST"
    JAR="$(find "$DEST" -type f -name 'epubcheck.jar' -print -quit)"
  fi
  if [ -z "$JAR" ] || [ ! -f "$JAR" ]; then
    echo "EPUBCheck JAR was not found after extracting the verified release." >&2
    exit 1
  fi
  if ! grep -Fq "export EPUBCHECK_JAR=\"$JAR\"" "$ENV_FILE"; then
    printf '\nexport EPUBCHECK_JAR="%s"\n' "$JAR" >> "$ENV_FILE"
  fi
  export EPUBCHECK_JAR="$JAR"
  echo "EPUBCheck $VERSION ready: $JAR"
}

ensure_tailscale() {
  if command -v tailscale >/dev/null 2>&1; then
    return
  fi
  echo "Tailscale is not installed. Installing from the official package repository…"
  SUDO=""
  [ "$(id -u)" -ne 0 ] && SUDO="sudo"
  . /etc/os-release
  CODENAME="${VERSION_CODENAME:-jammy}"
  $SUDO mkdir -p /usr/share/keyrings
  curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/${CODENAME}.noarmor.gpg" \
    | $SUDO tee /usr/share/keyrings/tailscale-archive-keyring.gpg >/dev/null
  curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/${CODENAME}.tailscale-keyring.list" \
    | $SUDO tee /etc/apt/sources.list.d/tailscale.list >/dev/null
  $SUDO apt-get update -qq
  $SUDO apt-get install -y -qq tailscale
}

ensure_ai_eval() {
  if [ "${TALEFORGE_INSTALL_LLM_EVAL:-0}" != "1" ]; then
    return
  fi
  HASH="$(sha256sum "$ROOT/requirements-ai-eval.txt" | cut -d' ' -f1)"
  MARKER="$RUNTIME_VENV/.ai-eval-$HASH"
  if [ ! -f "$MARKER" ]; then
    echo "Installing optional DeepEval LLM-evaluation profile…"
    "$RUNTIME_VENV/bin/python" -m pip install -r "$ROOT/requirements-ai-eval.txt"
    touch "$MARKER"
  else
    echo "Optional DeepEval profile already installed for this requirements hash."
  fi
}

ensure_venv() {
  if [ ! -x "$RUNTIME_VENV/bin/python" ]; then
    echo "Creating the fast /content virtualenv…"
    python -m venv --system-site-packages "$RUNTIME_VENV"
  fi
  REQ_HASH="$(sha256sum "$ROOT/requirements-lite.txt" "$ROOT/requirements-dev.txt" "$ROOT/requirements-orchestration.txt" | sha256sum | cut -d' ' -f1)"
  MARKER="$RUNTIME_VENV/.requirements-$REQ_HASH"
  if [ ! -f "$MARKER" ]; then
    echo "Installing Python dependencies into $RUNTIME_VENV for this runtime…"
    "$RUNTIME_VENV/bin/python" -m pip install --upgrade pip >/dev/null
    "$RUNTIME_VENV/bin/python" -m pip install -r "$ROOT/requirements-dev.txt"
    touch "$MARKER"
  else
    echo "Python dependencies already installed for this requirements hash."
  fi
}

if [ "$MODE" != "setup" ] && [ "$MODE" != "start" ]; then
  echo "usage: $0 [setup|start]" >&2
  exit 2
fi

echo "TaleForge persistent home: $PERSIST"
echo "TaleForge runtime venv   : $RUNTIME_VENV (fast /content disk)"
ensure_system_tools
ensure_epubcheck
ensure_tailscale
ensure_venv
ensure_ai_eval
# Refresh exports added by ensure_epubcheck for this shell and child processes.
# shellcheck disable=SC1090
source "$ENV_FILE"

if [ "$MODE" = "start" ]; then
  cd "$ROOT"
  if [ -z "${TALEFORGE_ACCESS_PIN:-}" ] || [ "${#TALEFORGE_ACCESS_PIN}" -lt 8 ]; then
    echo "TALEFORGE_ACCESS_PIN must contain at least 8 characters. Set it privately before start:" >&2
    echo "  %env TALEFORGE_ACCESS_PIN=change-this-private-pin" >&2
    exit 1
  fi
  if [ "${#SECRET_KEY}" -lt 32 ] || [ "$SECRET_KEY" = "dev-secret-key" ]; then
    echo "A persistent non-default SECRET_KEY is required; rerun setup." >&2
    exit 1
  fi
  bash "$ROOT/scripts/start_prefect_server.sh" start
  echo "Prefect dashboard: http://127.0.0.1:4200"
  echo "In a Colab cell, expose it on your phone with:"
  echo "  from google.colab.output import eval_js"
  echo "  print(eval_js('google.colab.kernel.proxyPort(4200)'))"
  exec bash "$ROOT/scripts/start_tailscale_ui.sh"
fi

echo
echo "Setup complete. Installed: Python test suite, Ruff, Hypothesis, local static/security tools, Prefect and EPUBCheck."
echo "Optional LLM-as-a-judge profile: set TALEFORGE_INSTALL_LLM_EVAL=1 before setup to install DeepEval."
echo "On every new Colab runtime run only:"
echo "  %env TALEFORGE_ACCESS_PIN=change-this-private-pin"
echo "  !bash $ROOT/scripts/colab_bootstrap.sh start"
