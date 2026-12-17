#!/usr/bin/env bash
set -euo pipefail

REPO_URL="${TPROG_REPO_URL:-https://github.com/TaurusGGBOY/tprog.git}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -f "${SCRIPT_DIR}/pyproject.toml" ] && grep -q 'name = "tprog"' "${SCRIPT_DIR}/pyproject.toml" 2>/dev/null; then
  PKG_SPEC="${SCRIPT_DIR}"
else
  PKG_SPEC="git+${REPO_URL}"
fi

if command -v uv >/dev/null 2>&1; then
  echo "Installing tprog via uv tool..."
  uv tool install --upgrade --force "${PKG_SPEC}"
elif command -v pipx >/dev/null 2>&1; then
  echo "Installing tprog via pipx..."
  pipx install --force "${PKG_SPEC}"
else
  echo "uv/pipx not found; installing into ~/.local/share/tprog/venv ..."
  VENV_DIR="${HOME}/.local/share/tprog/venv"
  BIN_DIR="${HOME}/.local/bin"
  mkdir -p "$(dirname "${VENV_DIR}")" "${BIN_DIR}"
  python3 -m venv "${VENV_DIR}"
  "${VENV_DIR}/bin/python" -m pip install --upgrade pip
  "${VENV_DIR}/bin/python" -m pip install --upgrade "${PKG_SPEC}"
  ln -sf "${VENV_DIR}/bin/tprog" "${BIN_DIR}/tprog"
  echo "Linked ${BIN_DIR}/tprog (ensure ~/.local/bin is in PATH)"
fi

TPROG_BIN="$(command -v tprog || echo "${HOME}/.local/bin/tprog")"
if [ -x "${TPROG_BIN}" ]; then
  "${TPROG_BIN}" install-skill
  echo "Done! Verify with: ${TPROG_BIN} --version"
else
  echo "tprog installed, please ensure your user bin directory (~/.local/bin) is on PATH and run: tprog install-skill"
fi
