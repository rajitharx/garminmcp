"""Garmin Connect MCP server.

Exposes personal Garmin Connect data (activities, sleep, steps, heart rate,
body battery) as MCP tools over stdio.

As of March 2026 Garmin fronts connect.garmin.com with Cloudflare TLS
fingerprinting that blocks plain HTTP clients (requests/curl/node fetch),
which broke garth and python-garminconnect. To get through it, every
request here runs *inside* a real browser, so it carries a genuine
fingerprint. Login is done once, manually, in your actual Safari (via
safaridriver/Selenium - avoids the profile-locking issues of driving a
real Chrome profile); the resulting cookies + CSRF token are cached to
disk and reused by headless Chrome for the data calls.
"""

import json
import os
import secrets
import stat
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from playwright.sync_api import sync_playwright
from selenium import webdriver
from selenium.webdriver.support.ui import WebDriverWait

SESSION_DIR = Path(os.environ.get("GARMIN_SESSION_DIR", Path.home() / ".garminmcp"))
SESSION_FILE = SESSION_DIR / "session.json"
MCP_TOKEN_FILE = SESSION_DIR / "mcp_token"

LOGIN_URL = "https://connect.garmin.com/modern"
ORIGIN_URL = "https://connect.garmin.com/site-status/garmin-connect-status.json"

mcp = MCPServer("garmin")


def _launch_real_chrome(p, headless: bool):
    """Launch installed Chrome (real TLS/automation fingerprint) if
    available, falling back to Playwright's bundled Chromium otherwise."""
    try:
        return p.chromium.launch(channel="chrome", headless=headless)
    except Exception:
        return p.chromium.launch(headless=headless)


def _load_session() -> dict[str, Any] | None:
    if not SESSION_FILE.exists():
        return None
    return json.loads(SESSION_FILE.read_text())


def _save_session(cookies: list[dict], csrf_token: str, display_name: str | None) -> None:
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    SESSION_FILE.write_text(
        json.dumps({"cookies": cookies, "csrf_token": csrf_token, "display_name": display_name})
    )
    SESSION_FILE.chmod(stat.S_IRUSR | stat.S_IWUSR)


@mcp.tool()
def garmin_login(timeout_seconds: int = 300) -> str:
    """Open Safari to log into Garmin Connect manually.

    Run this once (and again whenever calls start failing with an auth
    error - sessions expire after a few hours). It opens a Safari window
    via safaridriver; log in with your Garmin username/password (and any
    MFA) there - Safari's own Keychain-backed autofill should offer your
    saved password. This tool then detects success, captures the session,
    and closes the window.

    One-time setup required before this works: in Safari, enable
    Settings > Advanced > "Show features for web developers", then
    Develop menu > "Allow Remote Automation"; and run `safaridriver
    --enable` once in Terminal.

    Args:
        timeout_seconds: how long to wait for you to finish logging in.
    """
    try:
        driver = webdriver.Safari()
    except Exception as e:
        return (
            f"Could not start Safari automation: {e}. Make sure "
            "'Allow Remote Automation' is enabled in Safari's Develop menu "
            "and you've run `safaridriver --enable` once in Terminal."
        )

    try:
        driver.get(LOGIN_URL)
        try:
            WebDriverWait(driver, timeout_seconds).until(
                lambda d: "/modern" in d.current_url
                and "sso.garmin.com" not in d.current_url
            )
        except Exception:
            return (
                "Timed out waiting for login. Run garmin_login again and "
                "complete the sign-in in the Safari window that opens."
            )

        csrf_token = driver.execute_script(
            "return document.querySelector('meta[name=\"csrf-token\"]')?.content "
            "|| window.CSRF_TOKEN || '';"
        )
        cookies = [c for c in driver.get_cookies() if "garmin" in c["domain"]]

        display_name = None
        try:
            resp = driver.execute_async_script(
                """
                var callback = arguments[arguments.length - 1];
                fetch('/userprofile-service/socialProfile', {
                    headers: {'accept': 'application/json'},
                    credentials: 'include'
                }).then(r => r.ok ? r.json() : null).then(callback).catch(() => callback(null));
                """
            )
            if resp:
                display_name = resp.get("displayName")
        except Exception:
            pass
    finally:
        driver.quit()

    _save_session(cookies, csrf_token, display_name)
    return "Logged in and session saved." + (
        f" (display name: {display_name})" if display_name else ""
    )


@mcp.tool()
def check_session() -> str:
    """Check whether a saved Garmin session exists and still works."""
    session = _load_session()
    if not session:
        return "No saved session. Run garmin_login first."
    try:
        _api_get("/userprofile-service/socialProfile")
        return "Session is valid."
    except Exception as e:
        return f"Session appears invalid or expired: {e}. Run garmin_login again."


def _api_get(path: str, params: dict[str, Any] | None = None) -> Any:
    """GET a Garmin Connect API path, executed inside a real browser."""
    session = _load_session()
    if not session:
        raise RuntimeError("No saved Garmin session. Run the garmin_login tool first.")

    query = ""
    if params:
        from urllib.parse import urlencode

        query = "?" + urlencode({k: v for k, v in params.items() if v is not None})

    with sync_playwright() as p:
        browser = _launch_real_chrome(p, headless=True)
        context = browser.new_context()
        context.add_cookies(
            [
                {
                    "name": c["name"],
                    "value": c["value"],
                    "domain": c["domain"],
                    "path": "/",
                }
                for c in session["cookies"]
            ]
        )
        page = context.new_page()
        # Land on same-origin page first so relative fetch() calls work
        # and we don't trip an SSO redirect.
        page.goto(ORIGIN_URL, wait_until="domcontentloaded")

        result = page.evaluate(
            """
            async ({ path, csrfToken }) => {
                const r = await fetch(path, {
                    credentials: 'include',
                    headers: {
                        'accept': 'application/json, */*',
                        'connect-csrf-token': csrfToken,
                    },
                });
                const status = r.status;
                if (status === 401 || status === 403) {
                    return { error: 'auth', status };
                }
                if (status === 204) {
                    return { data: null };
                }
                const text = await r.text();
                try {
                    return { data: JSON.parse(text) };
                } catch {
                    return { error: 'parse', status, text };
                }
            }
            """,
            {"path": f"{path}{query}", "csrfToken": session["csrf_token"]},
        )
        browser.close()

    if result.get("error") == "auth":
        raise RuntimeError("Garmin session expired or unauthorized. Run garmin_login again.")
    if result.get("error"):
        raise RuntimeError(f"Garmin API error: {result}")
    return result["data"]


def _display_name() -> str:
    session = _load_session()
    name = session.get("display_name") if session else None
    if name:
        return name
    profile = _api_get("/userprofile-service/socialProfile")
    return profile["displayName"]


def _parse_date(value: str | None, default: date) -> date:
    if not value:
        return default
    return datetime.strptime(value, "%Y-%m-%d").date()


@mcp.tool()
def get_activities(limit: int = 10) -> list[dict]:
    """List recent Garmin activities (runs, rides, workouts, etc.).

    Args:
        limit: max number of activities to return, most recent first.
    """
    return _api_get(
        "/activitylist-service/activities/search/activities",
        {"limit": limit},
    )


@mcp.tool()
def get_steps(day: str | None = None) -> dict:
    """Get step count and goal for a given day.

    Args:
        day: date as YYYY-MM-DD, defaults to today.
    """
    d = _parse_date(day, date.today())
    return _api_get(
        f"/usersummary-service/usersummary/daily/{_display_name()}",
        {"calendarDate": d.isoformat()},
    )


@mcp.tool()
def get_sleep(day: str | None = None) -> dict:
    """Get sleep data (stages, duration, score) for a given night.

    Args:
        day: date as YYYY-MM-DD, defaults to today.
    """
    d = _parse_date(day, date.today())
    return _api_get(
        f"/wellness-service/wellness/dailySleepData/{_display_name()}",
        {"date": d.isoformat()},
    )


@mcp.tool()
def get_heart_rate(day: str | None = None) -> dict:
    """Get resting/daily heart rate data for a given day.

    Args:
        day: date as YYYY-MM-DD, defaults to today.
    """
    d = _parse_date(day, date.today())
    return _api_get(
        f"/wellness-service/wellness/dailyHeartRate/{_display_name()}",
        {"date": d.isoformat()},
    )


@mcp.tool()
def get_body_battery(days: int = 1) -> list[dict]:
    """Get Body Battery levels for the last N days.

    Args:
        days: number of days back from today to include (default 1 = today only).
    """
    end = date.today()
    start = end - timedelta(days=days - 1)
    return _api_get(
        "/wellness-service/wellness/bodyBattery/reports/daily",
        {"startDate": start.isoformat(), "endDate": end.isoformat()},
    )


def _load_or_create_mcp_token() -> str:
    """A random path secret gating the HTTP transport, since this server has
    no OAuth and exposes personal health data once tunneled to the internet.
    Persisted so the connector URL you register in claude.ai stays valid
    across restarts."""
    if MCP_TOKEN_FILE.exists():
        return MCP_TOKEN_FILE.read_text().strip()
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    MCP_TOKEN_FILE.write_text(token)
    MCP_TOKEN_FILE.chmod(stat.S_IRUSR | stat.S_IWUSR)
    return token


if __name__ == "__main__":
    if "--http" in sys.argv:
        token = _load_or_create_mcp_token()
        port = int(os.environ.get("GARMIN_MCP_PORT", "8765"))
        path = f"/mcp/{token}"
        print(f"Serving MCP over streamable-http on http://127.0.0.1:{port}{path}", file=sys.stderr)
        # Fronted by a Cloudflare tunnel whose Host header won't be
        # localhost, and whose hostname changes on every restart, so we rely
        # on the secret path token above rather than host allow-listing.
        mcp.run(
            transport="streamable-http",
            host="127.0.0.1",
            port=port,
            streamable_http_path=path,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
    else:
        mcp.run()
