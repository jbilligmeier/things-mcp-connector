#!/usr/bin/env bash
#
# Install (or uninstall) the things-mcp-connector LaunchAgents on macOS.
#
# Generates filled-in plists from your .env + detected tool paths, installs them
# to ~/Library/LaunchAgents, and (re)loads them. Idempotent — re-run anytime to
# apply config changes.
#
#   ./install.sh              install / reload (backend + gateway + ngrok tunnel)
#   ./install.sh --uninstall  stop and remove all three agents
#
# Opt-in keep-awake (prevents the Mac sleeping out the tunnel):
#   CAFFEINATE=1 ./install.sh
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LA_DIR="$HOME/Library/LaunchAgents"
BACKEND_LABEL="things-mcp-connector-backend"
GATEWAY_LABEL="things-mcp-connector"
NGROK_LABEL="things-mcp-connector-ngrok"
BACKEND_PLIST="$LA_DIR/$BACKEND_LABEL.plist"
GATEWAY_PLIST="$LA_DIR/$GATEWAY_LABEL.plist"
NGROK_PLIST="$LA_DIR/$NGROK_LABEL.plist"

bootout() {  # bootout a label and wait until it's fully gone (avoids bootstrap race)
  local label="$1" i
  if launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1; then
    launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  fi
  # launchd tears the job down asynchronously; bootstrapping before it's gone
  # fails with "5: Input/output error". Poll until it disappears.
  for i in $(seq 1 50); do
    launchctl print "gui/$(id -u)/$label" >/dev/null 2>&1 || return 0
    sleep 0.2
  done
}

if [[ "${1:-}" == "--uninstall" ]]; then
  bootout "$NGROK_LABEL"
  bootout "$GATEWAY_LABEL"
  bootout "$BACKEND_LABEL"
  rm -f "$BACKEND_PLIST" "$GATEWAY_PLIST" "$NGROK_PLIST"
  echo "Uninstalled. Your .env and repo are untouched."
  exit 0
fi

# --- Load and validate config ---------------------------------------------
[[ -f "$SCRIPT_DIR/.env" ]] || {
  echo "ERROR: $SCRIPT_DIR/.env not found. Copy .env.example to .env and fill it in." >&2
  exit 1
}
set -a; source "$SCRIPT_DIR/.env"; set +a
chmod 600 "$SCRIPT_DIR/.env"  # .env holds the live client secret — keep it owner-only

: "${PUBLIC_URL:?must be set in .env}"
: "${GOOGLE_CLIENT_ID:?must be set in .env}"
: "${GOOGLE_CLIENT_SECRET:?must be set in .env}"
if [[ -z "${ALLOWED_EMAILS:-}" ]]; then
  echo "ERROR: set ALLOWED_EMAILS in .env (fail closed)." >&2
  exit 1
fi

# --- Detect tools ----------------------------------------------------------
UV_BIN="$(command -v uv || true)"
[[ -n "$UV_BIN" ]] || { echo "ERROR: 'uv' not found on PATH." >&2; exit 1; }
UVX_BIN="$(command -v uvx || true)"
[[ -n "$UVX_BIN" ]] || { echo "ERROR: 'uvx' not found on PATH." >&2; exit 1; }
NGROK_BIN="$(command -v ngrok || true)"
[[ -n "$NGROK_BIN" ]] || { echo "ERROR: 'ngrok' not found on PATH." >&2; exit 1; }

PORT="${PORT:-8000}"
# Persistent things-mcp HTTP backend the gateway proxies (loopback only).
BACKEND_PORT="${BACKEND_PORT:-8001}"
BACKEND_URL="http://127.0.0.1:${BACKEND_PORT}/mcp"
TOOL_PATH="$(dirname "$UV_BIN"):/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
GATEWAY_PATH="$TOOL_PATH"
NGROK_PATH="$(dirname "$NGROK_BIN"):/usr/bin:/bin:/usr/sbin:/sbin"

# Private uv cache. The server runs from an environment inside uv's cache, so a
# global `uv cache clean` (or a cleanup app emptying ~/.cache) would delete it
# out from under the running process and break token refresh. Override with
# CONNECTOR_UV_CACHE_DIR in .env.
UV_CACHE_DIR="${CONNECTOR_UV_CACHE_DIR:-$HOME/Library/Application Support/things-mcp-connector/uv-cache}"
mkdir -p "$UV_CACHE_DIR" && chmod 700 "$UV_CACHE_DIR"

# --- Helpers to build the plist EnvironmentVariables block -----------------
xml()  { printf '%s' "$1" | sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g'; }
pair() { printf '        <key>%s</key>\n        <string>%s</string>' "$1" "$(xml "$2")"; }

ENV_BLOCK="$(pair PUBLIC_URL "$PUBLIC_URL")"
ENV_BLOCK+=$'\n'"$(pair GOOGLE_CLIENT_ID "$GOOGLE_CLIENT_ID")"
ENV_BLOCK+=$'\n'"$(pair GOOGLE_CLIENT_SECRET "$GOOGLE_CLIENT_SECRET")"
ENV_BLOCK+=$'\n'"$(pair ALLOWED_EMAILS "$ALLOWED_EMAILS")"
[[ -n "${HOST:-}"            ]] && ENV_BLOCK+=$'\n'"$(pair HOST "$HOST")"
ENV_BLOCK+=$'\n'"$(pair PORT "$PORT")"
[[ -n "${EMAIL_CLAIM:-}"     ]] && ENV_BLOCK+=$'\n'"$(pair EMAIL_CLAIM "$EMAIL_CLAIM")"
ENV_BLOCK+=$'\n'"$(pair BACKEND_URL "$BACKEND_URL")"
[[ -n "${JWT_SIGNING_KEY:-}" ]] && ENV_BLOCK+=$'\n'"$(pair JWT_SIGNING_KEY "$JWT_SIGNING_KEY")"
[[ -n "${ALLOWED_REDIRECT_URI_PATTERNS:-}" ]] && ENV_BLOCK+=$'\n'"$(pair ALLOWED_REDIRECT_URI_PATTERNS "$ALLOWED_REDIRECT_URI_PATTERNS")"
ENV_BLOCK+=$'\n'"$(pair UV_CACHE_DIR "$UV_CACHE_DIR")"
ENV_BLOCK+=$'\n'"$(pair PATH "$GATEWAY_PATH")"

# Opt-in keep-awake: prepend `caffeinate -i` to the gateway's argv.
CAFF_ARGS=""
if [[ "${CAFFEINATE:-}" == "1" ]]; then
  CAFF_ARGS=$'        <string>/usr/bin/caffeinate</string>\n        <string>-i</string>\n'
fi

mkdir -p "$LA_DIR"
# Logs go in a private folder, not world-readable /tmp.
LOG_DIR="$HOME/Library/Logs/things-mcp-connector"
mkdir -p "$LOG_DIR" && chmod 700 "$LOG_DIR"

# --- Backend plist: persistent things-mcp HTTP server (loopback only) -------
cat > "$BACKEND_PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- Generated by install.sh — do not edit by hand; edit .env and re-run. -->
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$BACKEND_LABEL</string>
    <!-- things-mcp reads the Things database under ~/Library/Group Containers,
         which is TCC-protected. This agent's binary ($UVX_BIN) must be granted
         Full Disk Access (System Settings > Privacy & Security > Full Disk
         Access) or things-mcp hangs at import. See README "Full Disk Access". -->
    <key>ProgramArguments</key>
    <array>
        <string>$UVX_BIN</string>
        <string>things-mcp@0.8.2</string>
    </array>
    <key>EnvironmentVariables</key>
    <dict>
        <key>THINGS_MCP_TRANSPORT</key>
        <string>http</string>
        <key>THINGS_MCP_PORT</key>
        <string>$BACKEND_PORT</string>
        <key>UV_CACHE_DIR</key>
        <string>$(xml "$UV_CACHE_DIR")</string>
        <key>PATH</key>
        <string>$TOOL_PATH</string>
    </dict>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>$LOG_DIR/$BACKEND_LABEL.log</string>
    <key>StandardErrorPath</key>
    <string>$LOG_DIR/$BACKEND_LABEL.err</string>
</dict>
</plist>
PLIST

# --- Gateway plist (contains secrets → 0600) -------------------------------
cat > "$GATEWAY_PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- Generated by install.sh — do not edit by hand; edit .env and re-run. -->
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$GATEWAY_LABEL</string>
    <key>ProgramArguments</key>
    <array>
$CAFF_ARGS        <string>$UV_BIN</string>
        <string>run</string>
        <!-- Exact dependency versions from server.py.lock. -->
        <string>--locked</string>
        <string>--script</string>
        <string>$SCRIPT_DIR/server.py</string>
    </array>
    <key>EnvironmentVariables</key>
    <dict>
$ENV_BLOCK
    </dict>
    <key>WorkingDirectory</key>
    <string>$SCRIPT_DIR</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>$LOG_DIR/$GATEWAY_LABEL.log</string>
    <key>StandardErrorPath</key>
    <string>$LOG_DIR/$GATEWAY_LABEL.err</string>
</dict>
</plist>
PLIST
chmod 600 "$GATEWAY_PLIST"

# --- ngrok plist -----------------------------------------------------------
cat > "$NGROK_PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<!-- Generated by install.sh — do not edit by hand; edit .env and re-run. -->
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$NGROK_LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$NGROK_BIN</string>
        <string>http</string>
        <!-- No local traffic inspector: it keeps full requests and responses
             (bearer tokens, tool results) on 127.0.0.1:4040+. -->
        <string>--inspect=false</string>
        <string>--url=$PUBLIC_URL</string>
        <!-- IPv4 loopback, not a bare port: "localhost" can resolve to ::1, where
             another program (e.g. a Docker container) may hold the same port. -->
        <string>127.0.0.1:$PORT</string>
    </array>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>$NGROK_PATH</string>
    </dict>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>$LOG_DIR/$NGROK_LABEL.log</string>
    <key>StandardErrorPath</key>
    <string>$LOG_DIR/$NGROK_LABEL.err</string>
</dict>
</plist>
PLIST

# --- (Re)load (backend first, then gateway, then tunnel) -------------------
bootout "$NGROK_LABEL"
bootout "$GATEWAY_LABEL"
bootout "$BACKEND_LABEL"
launchctl bootstrap "gui/$(id -u)" "$BACKEND_PLIST"
launchctl bootstrap "gui/$(id -u)" "$GATEWAY_PLIST"
launchctl bootstrap "gui/$(id -u)" "$NGROK_PLIST"

cat <<DONE

Installed and loaded:
  $BACKEND_PLIST  (things-mcp HTTP on 127.0.0.1:$BACKEND_PORT)
  $GATEWAY_PLIST
  $NGROK_PLIST

Public URL : $PUBLIC_URL/mcp
Inspect    : launchctl print gui/$(id -u)/$GATEWAY_LABEL | grep -i state
Logs       : tail -f $LOG_DIR/$GATEWAY_LABEL.log $LOG_DIR/$BACKEND_LABEL.log $LOG_DIR/$NGROK_LABEL.log
Uninstall  : $SCRIPT_DIR/install.sh --uninstall
DONE
