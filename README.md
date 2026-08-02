# garminmcp

An MCP server that exposes your Garmin Connect data (activities, steps, sleep,
heart rate, body battery) as tools for Claude, over stdio.

**Auth note:** as of March 2026, Garmin fronts connect.garmin.com with
Cloudflare TLS fingerprinting that blocks plain HTTP clients (this is what
broke `garth` and `python-garminconnect`). To get through it, every request
here runs inside a real headless Chromium browser via Playwright, so it
carries a genuine Chrome TLS fingerprint. Login itself is done once, by hand,
in a visible browser window that this server opens for you.

## Setup

```bash
uv sync
uv run playwright install chromium
```

Log in once via the `garmin_login` MCP tool (or run it directly):

```bash
uv run python -c "import server; print(server.garmin_login())"
```

A Chromium window opens — sign in with your Garmin username/password (and
MFA if you use it). On success, cookies + a CSRF token are cached to
`~/.garminmcp/session.json` (override the directory with `GARMIN_SESSION_DIR`).
Sessions expire after a few hours; when calls start failing with an auth
error, just run `garmin_login` again. `check_session` tells you if the
current session still works.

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
- Runs entirely locally over stdio; no hosting required unless you want it
  reachable remotely (e.g. from Claude web/mobile), in which case you'd
  switch to an HTTP/SSE transport and add your own auth in front of it.
- `session.json` contains live Garmin session cookies — treat it like a
  credential (it's saved with `0600` permissions and gitignored).
