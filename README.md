# things-mcp-connector

> [!WARNING]
> **For people who know what they're doing.** This project hosts infrastructure on your machine and exposes part of your computer to the public internet. Only use it if you fully understand every authentication and configuration step involved: OAuth, the tunnel, and the allowlist. Misconfiguring any of them can leave your data open to anyone.

**Use [Things 3](https://culturedcode.com/things/) from [Claude.ai](https://claude.ai) as a remote custom connector.** Self-hosted on your Mac, gated by Google OAuth so only people you allow can reach your tasks.

It's a thin, secret-free wrapper around [`hald/things-mcp`](https://github.com/hald/things-mcp): a [FastMCP](https://github.com/jlowin/fastmcp) gateway that adds the OAuth handshake Claude.ai requires and an email/domain allowlist, then proxies a local `things-mcp` HTTP server.

## Why I built this

I love Things. It's a non-optional part of my productivity, and honestly, the task managers Claude.ai supports out of the box just aren't close to as usable. So I wired Things into Claude myself.

Fair warning: this is a high-risk setup. It needs Full Disk Access and opens a port to the world, so I run my entire productivity stack on a dedicated Mac mini rather than my daily driver. If you do the same, do it with eyes open.

And please, Things: give us a real API. 🙏

```
Claude.ai ──HTTPS──▶ tunnel (e.g. ngrok) ──▶ 127.0.0.1:8000
                     your-domain.dev              │
                                          FastMCP gateway  (Google OAuth 2.1 + PKCE
                                                   │         + email/domain allowlist)
                                                   │ proxies HTTP
                                          things-mcp  ──▶  127.0.0.1:8001
                                                   │  (persistent backend)
                                              Things.app DB + URL scheme
```

Three small services, all installed by `./install.sh` as user LaunchAgents:

1. **backend**: `things-mcp` in HTTP mode on `127.0.0.1:8001` (loopback only).
2. **gateway**: `server.py`, running Google OAuth + allowlist and proxying the backend on `127.0.0.1:8000`.
3. **tunnel**: ngrok, exposing the gateway at your public HTTPS domain.

## Why it's shaped this way

- **Claude.ai remote connectors require OAuth 2.1 + PKCE** (no pasted tokens), so the server must run the flow itself.
- `hald/things-mcp` speaks HTTP but has **no auth**, so we wrap it.
- **FastMCP** provides the OAuth shim (DCR / PKCE / discovery metadata) and bridges login to Google.
- **The backend is a *persistent* HTTP server, not a per-request stdio spawn.** FastMCP opens a fresh backend session per request; spawning `uvx things-mcp` on every call makes `tools/list` time out on cold start. A long-lived backend keeps each request a cheap local connect.

Access control is two layers:

1. **Google consent screen**: set to *Internal* (Workspace) or *Testing* with named test users, so only chosen Google accounts can start the flow.
2. **Allowlist in `server.py`**: `ALLOWED_EMAILS` / `ALLOWED_DOMAINS` reject anyone else, even if they pass layer 1. The server **refuses to start** if neither is set.

## Requirements

> **macOS only.** It needs your GUI login session, the Things app running, and the local `~/Library` Things database. It cannot run headless or in a container.

- **Things 3** on the Mac, with URL scheme enabled (*Things ▸ Settings ▸ General ▸ Enable Things URLs*).
- **[uv](https://docs.astral.sh/uv/)**: install with `curl -LsSf https://astral.sh/uv/install.sh | sh` (provides `uv`/`uvx`).
- **Full Disk Access** for `uv` and `uvx` (see below). This is *required*, or the backend hangs.
- A **Google Cloud project** for an OAuth client.
- A **public HTTPS tunnel** to `127.0.0.1:8000` ([ngrok](https://ngrok.com/) with a static domain is the easy default; any tunnel works).

## Full Disk Access (required)

`things-mcp` reads the Things database under `~/Library/Group Containers/`, which macOS protects with TCC. Your Terminal may have access, but a **background LaunchAgent does not**. Without it, `things-mcp` **hangs at import** (no tools, no logs, never binds its port).

Grant it once: **System Settings ▸ Privacy & Security ▸ Full Disk Access ▸ +**, then add both:

```
~/.local/bin/uv
~/.local/bin/uvx
```

`~/.local` is hidden in Finder, so in the file picker press **⌘⇧.** to reveal hidden folders, or **⌘⇧G** and paste the folder `~/.local/bin`. Toggle both **on**, then re-run `./install.sh` (or `launchctl kickstart -k gui/$(id -u)/things-mcp-connector-backend`).

(If `uv`/`uvx` live elsewhere, grant access to wherever `command -v uv uvx` points.)

## Configuration

All config is environment variables (see [`.env.example`](.env.example)):

| Variable               | Required | Default                     | Purpose |
| ---------------------- | -------- | --------------------------- | ------- |
| `PUBLIC_URL`           | yes      | n/a                         | Public HTTPS URL of the gateway. Register `{PUBLIC_URL}/auth/callback` in Google. |
| `GOOGLE_CLIENT_ID`     | yes      | n/a                         | OAuth 2.0 Web client ID. |
| `GOOGLE_CLIENT_SECRET` | yes      | n/a                         | OAuth 2.0 Web client secret. |
| `ALLOWED_EMAILS`       | one of\* | n/a                         | Comma-separated exact addresses (case-insensitive). |
| `ALLOWED_DOMAINS`      | one of\* | n/a                         | Comma-separated domains, e.g. `example.com`. |
| `BACKEND_PORT`         | no       | `8001`                      | Local port for the persistent `things-mcp` backend (`install.sh`). |
| `BACKEND_URL`          | no       | `http://127.0.0.1:8001/mcp` | Backend the gateway proxies (`server.py`). |
| `HOST`                 | no       | `127.0.0.1`                 | Gateway bind address (keep on loopback; expose via the tunnel). |
| `PORT`                 | no       | `8000`                      | Gateway listen port. |
| `EMAIL_CLAIM`          | no       | `email`                     | Which OAuth claim carries the email. |
| `DEBUG`                | no       | `false`                     | Log decoded claims per request. |

\* At least one of `ALLOWED_EMAILS` / `ALLOWED_DOMAINS` must be set or the server exits.

## Quickstart

### 1. Create a Google OAuth client

1. [console.cloud.google.com](https://console.cloud.google.com) → select/create a project.
2. **APIs & Services ▸ OAuth consent screen** → *Internal* (Workspace) or *External* + *Testing* with your account as a test user. Add scopes `openid` and `.../auth/userinfo.email`.
3. **Credentials ▸ Create credentials ▸ OAuth client ID ▸ Web application.**
   - **Authorized redirect URI (exact):** `{PUBLIC_URL}/auth/callback`
4. Save the **Client ID** and **Client Secret**.

### 2. Configure

```bash
cp .env.example .env   # then fill in PUBLIC_URL, Google creds, ALLOWED_EMAILS
ngrok config add-authtoken <YOUR_NGROK_TOKEN>   # once
```

Grant **Full Disk Access** to `uv`/`uvx` (see above).

### 3. Install the services

```bash
./install.sh
```

This generates and loads all three LaunchAgents (backend, gateway, ngrok). Verify:

```bash
launchctl print gui/$(id -u)/things-mcp-connector | grep -i state
curl -s -o /dev/null -w "%{http_code}\n" $PUBLIC_URL/mcp   # → 401 (auth-gated = healthy)
```

### 4. Add the connector in Claude.ai

**Settings ▸ Connectors ▸ Add custom connector**:

- URL: `{PUBLIC_URL}/mcp`
- Leave the client-secret field **blank** (Dynamic Client Registration handles it).
- You'll be bounced to Google → sign in with an allowlisted account → the Things tools appear.

> **Verify the gate once.** Set `DEBUG=true` in `.env`, re-run `./install.sh`, connect, and check the `AUTHED CLAIMS:` log line (`/tmp/things-mcp-connector.err`) to confirm the email lives under the `email` claim (else set `EMAIL_CLAIM`). Don't trust the allowlist until you've seen it reject a non-allowed account. Set `DEBUG` back off afterward.

## Managing the services

`install.sh` is idempotent; re-run it anytime to apply `.env` changes. They're **user** LaunchAgents (not system daemons) because the gateway needs your GUI session and the Things DB. The gateway plist is `chmod 600` since it carries secrets.

```bash
./install.sh                 # install / reload all three
./install.sh --uninstall     # stop and remove all three
CAFFEINATE=1 ./install.sh    # opt-in keep-awake (see below)

# logs
tail -f /tmp/things-mcp-connector.log \
        /tmp/things-mcp-connector-backend.log \
        /tmp/things-mcp-connector-ngrok.log
```

> **Keep-awake:** a sleeping Mac drops the tunnel. Prevent automatic sleep (System Settings ▸ Battery/Displays), or install with `CAFFEINATE=1 ./install.sh` to wrap the gateway in `caffeinate -i`.

The plist **templates** in [`launchd/`](launchd/) are illustrative only; `install.sh` generates the real, filled-in plists.

## Secrets hygiene

- `server.py` reads secrets from **env only**, so it's safe to commit.
- Your filled-in `.env` is gitignored, and the generated plists live in `~/Library/LaunchAgents/` (gateway plist `0600`). Keep real client secrets out of git.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| **"No tools available" / backend never binds 8001 / empty backend log** | **Full Disk Access not granted** to `uv`/`uvx`. `things-mcp` hangs reading the protected Things DB. See above. |
| Claude "could not connect" immediately | tunnel down or wrong URL; check `curl {PUBLIC_URL}/mcp` |
| Redirects but login fails | redirect URI mismatch; must be exactly `{PUBLIC_URL}/auth/callback` |
| Logs in but tools never appear | allowlist rejecting; check `AUTHED CLAIMS` (set `DEBUG=true`), then fix `EMAIL_CLAIM` or the list |
| "Authorization with the MCP server failed" after a restart | client/session was registered with a prior process; remove and re-add the connector in Claude.ai |
| `Refusing to start...` on launch | neither `ALLOWED_EMAILS` nor `ALLOWED_DOMAINS` is set |
| Works, then dies | Mac slept (keep-awake) or ngrok free-session limit; check the ngrok log |
| `uv`/`uvx` not found under launchd | `PATH` in the plist missing `~/.local/bin` |

## Credits

- [hald/things-mcp](https://github.com/hald/things-mcp): the Things 3 MCP server this wraps (MIT).
- [FastMCP](https://github.com/jlowin/fastmcp): the OAuth + proxy framework.

## License

[MIT](LICENSE)
