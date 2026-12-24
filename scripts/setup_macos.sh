#!/usr/bin/env bash
set -euo pipefail

# One-step local setup for Apple Silicon Macs (M1/M2/M3/M4)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

echo "==> Setting up whole-foods-mcp in: ${REPO_DIR}"

# Ensure Homebrew (Apple Silicon) and ~/.local/bin are on PATH
export PATH="/opt/homebrew/bin:${HOME}/.local/bin:${PATH}"

if ! command -v uv >/dev/null 2>&1; then
  echo "==> uv not found. Installing uv..."
  if command -v brew >/dev/null 2>&1; then
    brew install uv
  else
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="${HOME}/.local/bin:${PATH}"
  fi
fi

UV_BIN="$(command -v uv)"
echo "==> Using uv at: ${UV_BIN}"

cd "${REPO_DIR}"
echo "==> Syncing Python 3.11+ environment and dependencies..."
"${UV_BIN}" sync

if [ -d "/Applications/Google Chrome.app" ]; then
  echo "==> Detected Google Chrome.app (will be used for Amazon sign-in / password manager support)."
fi

echo "==> Installing Playwright Chromium fallback (native arm64 on Apple Silicon)..."
"${UV_BIN}" run playwright install chromium

mkdir -p "${HOME}/.config/whole-foods-mcp"
chmod 700 "${HOME}/.config/whole-foods-mcp"

echo ""
echo "=================================================================="
echo "Setup complete! Add this to your local MCP client config"
echo "(e.g. ~/Library/Application Support/Claude/claude_desktop_config.json"
echo "or Cursor / Antigravity MCP settings):"
echo "=================================================================="
cat <<EOF
{
  "mcpServers": {
    "whole-foods": {
      "command": "${UV_BIN}",
      "args": ["--directory", "${REPO_DIR}", "run", "python", "server.py"]
    }
  }
}
EOF
echo ""
echo "First run:"
echo "  1. Restart your MCP client."
echo "  2. Ask your agent: 'Check my Whole Foods session' or 'Log in to Amazon'."
echo "  3. Sign in via the Chrome window, confirm your delivery address (top-left),"
echo "     then tell your agent: 'Save my Whole Foods session'."
