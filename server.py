# /// script
# requires-python = ">=3.11"
# dependencies = ["fastmcp>=2.14.7,<2.15"]
# ///
"""
things-mcp-connector — an authenticated HTTP gateway for Things 3's built-in MCP server.

Wraps the local MCP server that ships inside Things (3.26+) behind FastMCP so it
can be used as a remote custom connector from Claude.ai, which requires:
  - Google OAuth 2.1 + PKCE (the handshake Claude.ai's custom connectors expect), and
  - an allowlist so only people you choose can reach your Things data.

Configuration is entirely via environment variables (see .env.example). Run on a
Mac, inside your GUI session, with Things.app running:

    PUBLIC_URL=https://your-domain.ngrok-free.dev \
    GOOGLE_CLIENT_ID=...apps.googleusercontent.com \
    GOOGLE_CLIENT_SECRET=GOCSPX-... \
    ALLOWED_EMAILS=you@example.com \
    uv run server.py

Then point a tunnel (e.g. ngrok) at 127.0.0.1:8020 and add
{PUBLIC_URL}/mcp as a custom connector in Claude.ai. See README.md.
"""
import os
from urllib.parse import urlsplit

from fastmcp.client.transports import StdioTransport
from fastmcp.server.proxy import FastMCPProxy, ProxyClient
from fastmcp.server.auth.providers.google import GoogleProvider
from mcp.server.auth.provider import RegistrationError
from fastmcp.server.middleware import Middleware, MiddlewareContext
from fastmcp.server.dependencies import get_access_token
from fastmcp.exceptions import ToolError


def _split_env(name: str) -> set[str]:
    """Parse a comma-separated, case-insensitive env var into a set."""
    return {v.strip().lower() for v in os.environ.get(name, "").split(",") if v.strip()}


# --- Access control --------------------------------------------------------
# Allow only specific Google account(s), matched by exact email address
# (case-insensitive; comma-separated if you ever need more than one). Built for
# single-user personal use, so there is no domain-based allowlisting: only the
# exact addresses listed here can connect. MUST be set (see the fail-closed guard
# below), so a misconfigured deploy never exposes your Things to anyone who
# merely completes the Google login.
ALLOWED_EMAILS = _split_env("ALLOWED_EMAILS")

# Which OAuth claim carries the email. With the userinfo.email scope this is
# normally "email"; flip on DEBUG and check the AUTHED CLAIMS log if unsure.
EMAIL_CLAIM = os.environ.get("EMAIL_CLAIM", "email")

# When truthy, log the decoded claims of each request (handy on first connect).
DEBUG = os.environ.get("DEBUG", "").strip().lower() in {"1", "true", "yes", "on"}

if not ALLOWED_EMAILS:
    raise SystemExit(
        "Refusing to start: set ALLOWED_EMAILS to the exact Google address "
        "allowed to connect. Without it, any Google account that completes the "
        "OAuth flow could read and write your Things."
    )

# MCP clients (Claude.ai) register their own redirect URI via Dynamic Client
# Registration. Constrain which ones we'll accept so a rogue client can't
# register an attacker-controlled callback. Comma-separated fnmatch globs;
# override via ALLOWED_REDIRECT_URI_PATTERNS (e.g. to add a localhost dev client).
# fastmcp's pattern list alone does NOT stop a client registering any redirect URI
# (it falls back to the client's own registered URIs), so registration itself is
# checked: https, host exactly in ALLOWED_REDIRECT_HOSTS, no userinfo or port;
# or http on a loopback host (any port).
ALLOWED_REDIRECT_HOSTS = {
    h.strip().lower()
    for h in os.environ.get("ALLOWED_REDIRECT_HOSTS", "claude.ai,claude.com").split(",")
    if h.strip()
}
# Loopback callbacks (RFC 8252 §7.3) for local clients like Claude Code: any port,
# plain http is fine because the redirect never leaves the user's machine.
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
ALLOWED_REDIRECT_URI_PATTERNS = [f"https://{h}/*" for h in sorted(ALLOWED_REDIRECT_HOSTS)] + [
    "http://localhost:*", "http://127.0.0.1:*", "http://[::1]:*"]


def _redirect_ok(uri) -> bool:
    try:
        u = urlsplit(str(uri))
        port = u.port
    except ValueError:
        return False
    if u.username is not None or u.password is not None or u.fragment:
        return False
    host = (u.hostname or "").lower()
    if u.scheme == "http" and host in LOOPBACK_HOSTS:
        return True
    return u.scheme == "https" and port in (None, 443) and host in ALLOWED_REDIRECT_HOSTS


class StrictGoogleProvider(GoogleProvider):
    """GoogleProvider that refuses client registrations with foreign redirect URIs."""

    async def register_client(self, client_info):
        uris = list(client_info.redirect_uris or [])
        if not uris or not all(_redirect_ok(u) for u in uris):
            raise RegistrationError(
                error="invalid_redirect_uri",
                error_description="redirect_uris must be https on an allowed host, or http on localhost")
        return await super().register_client(client_info)


def _is_allowed(claims: dict) -> bool:
    """Allow only the exact Google address(es) listed in ALLOWED_EMAILS
    (case-insensitive). Single-user by design: no domain matching."""
    email = (claims.get(EMAIL_CLAIM) or "").strip().lower()
    return bool(email) and email in ALLOWED_EMAILS


class OnlyAllowed(Middleware):
    """Reject any authenticated user not on the email allowlist."""

    async def on_request(self, context: MiddlewareContext, call_next):
        token = get_access_token()  # already validated by GoogleProvider
        claims = (token.claims if token else None) or {}
        email = claims.get(EMAIL_CLAIM)
        if DEBUG:
            # Log only the decision inputs, never the full claims dict (PII/token).
            print(f"AUTHED: email={email!r} verified={claims.get('email_verified')!r}", flush=True)
        if not _is_allowed(claims):
            raise ToolError("Not authorized")
        return await call_next(context)


# Stable JWT signing key so the persistent OAuth disk store stays decryptable
# across gateway restarts (and survives a Google client-secret rotation). When
# unset, fastmcp derives the key from the client secret, which silently
# invalidates every stored session on a version change or a secret rotation.
JWT_SIGNING_KEY = os.environ.get("JWT_SIGNING_KEY", "").strip()
_auth_kwargs = {"jwt_signing_key": JWT_SIGNING_KEY} if JWT_SIGNING_KEY else {}

# --- OAuth provider --------------------------------------------------------
auth = StrictGoogleProvider(
    client_id=os.environ["GOOGLE_CLIENT_ID"],
    client_secret=os.environ["GOOGLE_CLIENT_SECRET"],
    base_url=os.environ["PUBLIC_URL"],  # public tunnel URL, e.g. https://x.ngrok-free.dev
    required_scopes=["openid", "https://www.googleapis.com/auth/userinfo.email"],
    allowed_client_redirect_uris=ALLOWED_REDIRECT_URI_PATTERNS,
    **_auth_kwargs,  # stable jwt_signing_key when JWT_SIGNING_KEY is set
    # redirect_path defaults to "/auth/callback"; register {base_url}/auth/callback in Google.
)

# --- Proxy Things' built-in MCP server behind our auth server --------------
# Things 3.26+ ships a stdio MCP server (`thingscli mcp`) that talks to the app
# itself, so nothing here touches the Things database. Each request gets its own
# transport and process, which exits with it: a shared one would let concurrent
# requests close each other's connection. Startup is well under 0.1s, and an app
# update or restart can't leave a stale process behind.
THINGSCLI = os.environ.get(
    "THINGSCLI_PATH", "/Applications/Things3.app/Contents/MacOS/thingscli")
if not os.access(THINGSCLI, os.X_OK):
    raise SystemExit(f"Refusing to start: {THINGSCLI} not found. Things 3.26 or later is required.")

# The proxy doesn't forward the backend's own instructions, so restate the key ones.
INSTRUCTIONS = (
    "Things 3 to-dos on the user's Mac, through the app's built-in MCP server. "
    "Use only these tools for Things data; never open its database files. "
    "DeleteItems is permanent: to remove to-dos or projects, prefer moving them to the "
    "Trash (set trashed with CreateOrUpdateItems). Use dryRun when unsure what a change "
    "will affect. Window tools act on the Mac's screen, which the user may not be at."
)


def _things_client() -> ProxyClient:
    return ProxyClient(StdioTransport(THINGSCLI, ["mcp"], keep_alive=False))


mcp = FastMCPProxy(
    client_factory=_things_client,
    name="Things", instructions=INSTRUCTIONS, auth=auth)
mcp.add_middleware(OnlyAllowed())


if __name__ == "__main__":
    mcp.run(
        transport="http",
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8020")),
    )
