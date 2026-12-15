# garminmcp

An MCP server that exposes your Garmin Connect data (activities, steps, sleep,
heart rate, body battery) as tools for Claude, over stdio (default) or
streamable HTTP (`--http`, for remote access).

**Auth note:** as of March 2026, Garmin fronts connect.garmin.com with
Cloudflare TLS fingerprinting that blocks plain HTTP clients (this is what
broke `garth` and `python-garminconnect`). To get through it, every request
here runs inside a real headless Chromium browser via Playwright, so it
carries a genuine Chrome TLS fingerprint. Login itself is done once, by
hand, in your actual **Safari** (via `safaridriver`/Selenium) — this avoids
the profile-locking headaches of driving a real Chrome profile.

## Setup

```bash
uv sync
uv run playwright install chromium
```

One-time Safari setup (needed for the login step only):

1. Safari → Settings → Advanced → enable "Show features for web developers"
2. Safari's new Develop menu → enable "Allow Remote Automation"
3. In Terminal: `safaridriver --enable` (prompts for your admin password)

Log in once via the `garmin_login` MCP tool (or run it directly):

```bash
uv run python -c "import server; print(server.garmin_login())"
```

A Safari window opens on Garmin's sign-in page; Safari's own Keychain-backed
autofill should offer your saved Garmin password there. On success, cookies
+ a CSRF token are cached to `~/.garminmcp/session.json` (override the
directory with `GARMIN_SESSION_DIR`). Sessions expire after a few hours;
when calls start failing with an auth error, just run `garmin_login` again.
`check_session` tells you if the current session still works.

## Using it with Claude Code / Claude Desktop

Add it as a local MCP server (stdio transport), e.g. in Claude Desktop's
`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "garmin": {
      "command": "uv",
      "args": ["--directory", "/Users/rajitha/Development/garminmcp", "run", "server.py"]
    }
  }
}
```

Or with the Claude Code CLI:

```bash
claude mcp add garmin -- uv --directory /Users/rajitha/Development/garminmcp run server.py
```

## Remote access (claude.ai web/mobile) over HTTP

Run the server with the streamable-HTTP transport instead of stdio:

```bash
uv run server.py --http
```

It listens on `127.0.0.1:8765` (override with `GARMIN_MCP_PORT`) and serves
MCP at `/mcp/<token>`. The token is a random secret generated on first run
and stored in `~/.garminmcp/mcp_token` (mode `0600`), so the URL stays the
same across restarts. The startup log prints the full local URL.

To reach it from claude.ai, expose it with a Cloudflare tunnel:

```bash
cloudflared tunnel --url http://127.0.0.1:8765
```

Then add a custom connector in claude.ai with the URL
`https://<tunnel-host>/mcp/<token>`.

**Security:** there is no OAuth. The secret path is the only thing
protecting your health data, so treat the full URL like a password: don't
share or commit it. Delete `~/.garminmcp/mcp_token` to rotate it (a new one
is created on next start; update the connector URL).

**Caveats:**
- A quick tunnel gets a new hostname on every restart, so you must
  re-register the connector URL each time. Use a named Cloudflare tunnel for
  a stable hostname.
- Garmin login still requires Safari on this Mac, so when the session expires
  you need to run `garmin_login` locally.
- DNS-rebinding protection is disabled in this mode (the tunnel's Host header
  isn't localhost); the secret path token is what gates access.

## Tools

- `garmin_login(timeout_seconds)` — opens a browser window for manual login
- `check_session()` — checks whether the saved session still works
- `get_activities(limit)` — recent activities
- `get_steps(day)` — step count/goal for a day
- `get_sleep(day)` — sleep stages/score for a night
- `get_heart_rate(day)` — daily heart rate data
- `get_body_battery(days)` — Body Battery levels over N days

Dates are `YYYY-MM-DD`; omit to default to today.

## Notes

- This uses Garmin's unofficial web API surface, not an officially
  registered app — no Garmin developer registration needed, but it's
  inherently fragile: Garmin can change auth/endpoints without notice (as
  happened in March 2026), which may require updating this server again.
- Runs entirely locally; no hosting required. Remote access (e.g. from
  Claude web/mobile) is optional via `--http` plus a tunnel, see above.
- `session.json` contains live Garmin session cookies — treat it like a
  credential (it's saved with `0600` permissions and gitignored).
