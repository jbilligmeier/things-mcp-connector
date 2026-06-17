# /// script
# requires-python = ">=3.11"
# dependencies = ["fastmcp>=2.11,<3"]
# ///
# NB: the gateway only proxies the HTTP backend and never imports things-mcp, so
# things-mcp is intentionally NOT a dependency here. The backend is pinned
# separately (uvx things-mcp@0.8.1 in install.sh). things-mcp 0.8.x requires
# fastmcp>=3, which would conflict with the <3 pin this OAuth-proxy flow needs.
"""
things-mcp-connector — an authenticated HTTP gateway for the Things 3 MCP server.

Wraps a running `hald/things-mcp` HTTP backend behind FastMCP so it can be used
as a remote custom connector from Claude.ai, which requires:
  - Google OAuth 2.1 + PKCE (the handshake Claude.ai's custom connectors expect), and
  - an allowlist so only people you choose can reach your Things data.

Configuration is entirely via environment variables (see .env.example). Run on a
Mac, inside your GUI session, with Things.app running:

    PUBLIC_URL=https://your-domain.ngrok-free.dev \
    GOOGLE_CLIENT_ID=...apps.googleusercontent.com \
    GOOGLE_CLIENT_SECRET=GOCSPX-... \
    ALLOWED_EMAILS=you@example.com \
    uv run server.py

Then point a tunnel (e.g. ngrok) at 127.0.0.1:8000 and add
{PUBLIC_URL}/mcp as a custom connector in Claude.ai. See README.md.
"""
import os

from fastmcp import FastMCP
from fastmcp.server.auth.providers.google import GoogleProvider
from fastmcp.server.middleware import Middleware, MiddlewareContext
from fastmcp.server.dependencies import get_access_token
from fastmcp.exceptions import ToolError


def _split_env(name: str) -> set[str]:
    """Parse a comma-separated, case-insensitive env var into a set."""
    return {v.strip().lower() for v in os.environ.get(name, "").split(",") if v.strip()}


# --- Access control --------------------------------------------------------
# Two independent allowlists; an identity passes if it matches EITHER.
#   ALLOWED_EMAILS  — exact addresses, e.g. "you@example.com,teammate@example.com"
#   ALLOWED_DOMAINS — whole domains,    e.g. "example.com"
# Both are case-insensitive. At least one MUST be set — see the fail-closed
# guard below — so a misconfigured deploy never exposes your Things to anyone
# who merely completes the Google login.
ALLOWED_EMAILS = _split_env("ALLOWED_EMAILS")
ALLOWED_DOMAINS = _split_env("ALLOWED_DOMAINS")

# Which OAuth claim carries the email. With the userinfo.email scope this is
# normally "email"; flip on DEBUG and check the AUTHED CLAIMS log if unsure.
EMAIL_CLAIM = os.environ.get("EMAIL_CLAIM", "email")

# When truthy, log the decoded claims of each request (handy on first connect).
DEBUG = os.environ.get("DEBUG", "").strip().lower() in {"1", "true", "yes", "on"}

if not ALLOWED_EMAILS and not ALLOWED_DOMAINS:
    raise SystemExit(
        "Refusing to start: set ALLOWED_EMAILS and/or ALLOWED_DOMAINS to gate "
        "access. Without an allowlist, any Google account that completes the "
        "OAuth flow could read and write your Things."
    )

# MCP clients (Claude.ai) register their own redirect URI via Dynamic Client
# Registration. Constrain which ones we'll accept so a rogue client can't
# register an attacker-controlled callback. Comma-separated fnmatch globs;
# override via ALLOWED_REDIRECT_URI_PATTERNS (e.g. to add a localhost dev client).
ALLOWED_REDIRECT_URI_PATTERNS = [
    p.strip()
    for p in os.environ.get(
        "ALLOWED_REDIRECT_URI_PATTERNS",
        "https://claude.ai/*,https://claude.com/*,"
        "https://*.claude.ai/*,https://*.claude.com/*",
    ).split(",")
    if p.strip()
]


def _is_allowed(claims: dict) -> bool:
    """Authorize a request from its OAuth claims. An exact ALLOWED_EMAILS match
    is trusted as-is (a pre-authorized address you control). A domain match
    additionally requires a Google-verified email, since an unverified address
    in an allowed domain is attacker-settable."""
    email = (claims.get(EMAIL_CLAIM) or "").strip().lower()
    if not email:
        return False
    if email in ALLOWED_EMAILS:
        return True
    return _is_verified(claims) and email.rpartition("@")[2] in ALLOWED_DOMAINS


def _is_verified(claims: dict) -> bool:
    """Google must assert the email is verified — otherwise the address is
    attacker-settable and the allowlist (esp. ALLOWED_DOMAINS) is spoofable."""
    v = claims.get("email_verified")
    return v is True or (isinstance(v, str) and v.strip().lower() == "true")


class OnlyAllowed(Middleware):
    """Reject any authenticated user not on the email/domain allowlist."""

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
auth = GoogleProvider(
    client_id=os.environ["GOOGLE_CLIENT_ID"],
    client_secret=os.environ["GOOGLE_CLIENT_SECRET"],
    base_url=os.environ["PUBLIC_URL"],  # public tunnel URL, e.g. https://x.ngrok-free.dev
    required_scopes=["openid", "https://www.googleapis.com/auth/userinfo.email"],
    allowed_client_redirect_uris=ALLOWED_REDIRECT_URI_PATTERNS,
    **_auth_kwargs,  # stable jwt_signing_key when JWT_SIGNING_KEY is set
    # redirect_path defaults to "/auth/callback"; register {base_url}/auth/callback in Google.
)

# --- Proxy a persistent Things MCP HTTP backend behind our auth server ------
# We proxy an already-running things-mcp HTTP server (its own service) rather
# than a `uvx things-mcp` stdio command. FastMCP's proxy opens a *fresh backend
# session per request*; against a stdio command that spawns a new subprocess on
# every call, whose cold start makes tools/list time out ("no tools available").
# Pointing at a persistent HTTP backend makes each request a cheap local connect.
# Start the backend with: THINGS_MCP_TRANSPORT=http THINGS_MCP_PORT=8001 uvx things-mcp
BACKEND_URL = os.environ.get("BACKEND_URL", "http://127.0.0.1:8001/mcp")

mcp = FastMCP.as_proxy(BACKEND_URL, name="Things", auth=auth)
mcp.add_middleware(OnlyAllowed())


if __name__ == "__main__":
    mcp.run(
        transport="http",
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8000")),
    )
