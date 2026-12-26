# things-mcp-connector

> [!WARNING]
> **For people who know what they're doing.** This project hosts infrastructure on your machine and exposes part of your computer to the public internet. Only use it if you fully understand every authentication and configuration step involved: OAuth, the tunnel, and the allowlist. Misconfiguring any of them can leave your data open to anyone.

**Use [Things 3](https://culturedcode.com/things/) from [Claude.ai](https://claude.ai) as a remote custom connector.** Self-hosted on your Mac, gated by Google OAuth so only people you allow can reach your tasks.

It's a thin, secret-free wrapper around the MCP server [built into Things 3.26+](https://culturedcode.com/things/support/articles/8842121/): a [FastMCP](https://github.com/jlowin/fastmcp) gateway that adds the OAuth handshake Claude.ai requires and an email allowlist, then proxies Things' own local server.

**Why not Things' own cloud connector?** Cultured Code's cloud MCP server can add to-dos but can't read your lists. This gives Claude on the web and your phone the full local server.

## Why I built this

I love Things. It's a non-optional part of my productivity, and honestly, the task managers Claude.ai supports out of the box just aren't close to as usable. So I wired Things into Claude myself.

Fair warning: this is a high-risk setup. It opens a port to the world, so I run my entire productivity stack on a dedicated Mac mini rather than my daily driver. If you do the same, do it with eyes open.

Things now ships an official MCP server, so this project no longer reads the Things database itself. 🎉

```
Claude.ai ──HTTPS──▶ tunnel (e.g. ngrok) ──▶ 127.0.0.1:8020
                     your-domain.dev              │
                                          FastMCP gateway  (Google OAuth 2.1 + PKCE
                                                   │         + email allowlist)
                                                   │ runs per request (stdio)
                                          thingscli mcp  (inside Things3.app)
                                                   │
                                              Things.app
```

Two small services, both installed by `./install.sh` as user LaunchAgents:

1. **gateway**: `server.py`, running Google OAuth + allowlist and proxying Things' built-in server on `127.0.0.1:8020`.
2. **tunnel**: ngrok, exposing the gateway at your public HTTPS domain.

## Why it's shaped this way

- **Claude.ai remote connectors require OAuth 2.1 + PKCE** (no pasted tokens), so the server must run the flow itself.
- Things' built-in server is **local only** (stdio, no auth), so we wrap it.
- **FastMCP** provides the OAuth shim (DCR / PKCE / discovery metadata) and bridges login to Google.
- **Each request runs its own `thingscli mcp` process.** It starts in well under 0.1 seconds, concurrent requests can't interfere, and Things can update itself without leaving a stale process behind.

Access control is two layers:

1. **Google consent screen**: set to *Internal* (Workspace) or *Testing* with named test users, so only chosen Google accounts can start the flow.
2. **Allowlist in `server.py`**: `ALLOWED_EMAILS` rejects anyone else, even if they pass layer 1. The server **refuses to start** if it isn't set.

## Requirements

> **macOS only.** It needs your GUI login session, and the Things app. It cannot run headless or in a container.

- **Things 3.26 or later** on the Mac, with local MCP access allowed (see below).
- **[uv](https://docs.astral.sh/uv/)**: install with `curl -LsSf https://astral.sh/uv/install.sh | sh`.
- A **Google Cloud project** for an OAuth client.
- A **public HTTPS tunnel** to `127.0.0.1:8020` ([ngrok](https://ngrok.com/) with a static domain is the easy default; any tunnel works).

## Allow access in Things (required)

Things asks the first time an AI app connects: *"An AI app on this Mac wants to use Things."* Click **Allow**. You can change it later in **Things ▸ Settings ▸ Advanced**.

This applies to the whole Mac: once allowed, **any** AI app on it can read and change your to-dos.

Upgrading from a version that used `things-mcp`? Re-run `./install.sh`; it removes the old backend service. Full Disk Access for `uv`/`uvx` is no longer needed by this project.

## Configuration

All config is environment variables (see [`.env.example`](.env.example)):

| Variable               | Required | Default                     | Purpose |
| ---------------------- | -------- | --------------------------- | ------- |
| `PUBLIC_URL`           | yes      | n/a                         | Public HTTPS URL of the gateway. Register `{PUBLIC_URL}/auth/callback` in Google. |
| `GOOGLE_CLIENT_ID`     | yes      | n/a                         | OAuth 2.0 Web client ID. |
| `GOOGLE_CLIENT_SECRET` | yes      | n/a                         | OAuth 2.0 Web client secret. |
| `ALLOWED_EMAILS`       | yes      | n/a                         | Comma-separated exact addresses (case-insensitive). |
| `THINGSCLI_PATH`       | no       | in `/Applications/Things3.app` | Things' built-in MCP server. |
| `HOST`                 | no       | `127.0.0.1`                 | Gateway bind address (keep on loopback; expose via the tunnel). |
| `PORT`                 | no       | `8020`                      | Gateway listen port. |
| `EMAIL_CLAIM`          | no       | `email`                     | Which OAuth claim carries the email. |
| `DEBUG`                | no       | `false`                     | Log decoded claims per request. |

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

### 3. Install the services

```bash
./install.sh
```

This generates and loads both LaunchAgents (gateway, ngrok). Verify:

```bash
launchctl print gui/$(id -u)/things-mcp-connector | grep -i state
curl -s -o /dev/null -w "%{http_code}\n" $PUBLIC_URL/mcp   # → 401 (auth-gated = healthy)
```

### 4. Add the connector in Claude.ai

**Settings ▸ Connectors ▸ Add custom connector**:

- URL: `{PUBLIC_URL}/mcp`
- Leave the client-secret field **blank** (Dynamic Client Registration handles it).
- You'll be bounced to Google → sign in with an allowlisted account → the Things tools appear.

> **Verify the gate once.** Set `DEBUG=true` in `.env`, re-run `./install.sh`, connect, and check the `AUTHED CLAIMS:` log line (`~/Library/Logs/things-mcp-connector/things-mcp-connector.err`) to confirm the email lives under the `email` claim (else set `EMAIL_CLAIM`). Don't trust the allowlist until you've seen it reject a non-allowed account. Set `DEBUG` back off afterward.

## Managing the services

`install.sh` is idempotent; re-run it anytime to apply `.env` changes. They're **user** LaunchAgents (not system daemons) because the gateway needs your GUI session and the Things app. The gateway plist is `chmod 600` since it carries secrets.

```bash
./install.sh                 # install / reload both
./install.sh --uninstall     # stop and remove both
CAFFEINATE=1 ./install.sh    # opt-in keep-awake (see below)

# logs
tail -f ~/Library/Logs/things-mcp-connector/things-mcp-connector.log \
        ~/Library/Logs/things-mcp-connector/things-mcp-connector-ngrok.log
```

> **Keep-awake:** a sleeping Mac drops the tunnel. Prevent automatic sleep (System Settings ▸ Battery/Displays), or install with `CAFFEINATE=1 ./install.sh` to wrap the gateway in `caffeinate -i`.

The plist **templates** in [`launchd/`](launchd/) are illustrative only; `install.sh` generates the real, filled-in plists.

## Secrets hygiene

- `server.py` reads secrets from **env only**, so it's safe to commit.
- Your filled-in `.env` is gitignored, and the generated plists live in `~/Library/LaunchAgents/` (gateway plist `0600`). Keep real client secrets out of git.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| Tools listed but calls fail | local MCP not allowed in Things ▸ Settings ▸ Advanced, or Things needs opening on the Mac |
| `Refusing to start: ... thingscli not found` | Things is older than 3.26, or not in `/Applications` (set `THINGSCLI_PATH`) |
| Claude "could not connect" immediately | tunnel down or wrong URL; check `curl {PUBLIC_URL}/mcp` |
| Redirects but login fails | redirect URI mismatch; must be exactly `{PUBLIC_URL}/auth/callback` |
| Logs in but tools never appear | allowlist rejecting; check `AUTHED CLAIMS` (set `DEBUG=true`), then fix `EMAIL_CLAIM` or the list |
| "Authorization with the MCP server failed" after a restart | client/session was registered with a prior process; remove and re-add the connector in Claude.ai |
| `Refusing to start...` on launch | `ALLOWED_EMAILS` is not set |
| Works, then dies | Mac slept (keep-awake) or ngrok free-session limit; check the ngrok log |
| `uv` not found under launchd | `PATH` in the plist missing `~/.local/bin` |

## Credits

- [Cultured Code](https://culturedcode.com/things/): Things and its built-in MCP server.
- [hald/things-mcp](https://github.com/hald/things-mcp): the server this wrapped before Things had its own (MIT).
- [FastMCP](https://github.com/jlowin/fastmcp): the OAuth + proxy framework.

## License

[MIT](LICENSE)
