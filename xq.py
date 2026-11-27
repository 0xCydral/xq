#!/usr/bin/env python3
"""xq: a compact, cache-backed X/Twitter reader.

Raw X JSON costs several kilobytes per post. xq returns one line per post plus
a machine-readable status footer, and stores fetched records in local SQLite
so repeat reads do not need another request.

Run ``python3 xq.py --help`` or install the package and run ``xq --help``.
The offline suite runs with ``python3 test_xq.py`` or ``python3 xq.py --selftest``.
Search can optionally use a logged-in browser through the agent-browser CLI.
That fallback is disabled by default and only attaches to an explicit CDP
endpoint; it never starts a browser.

The primary upstream is the keyless FxTwitter v2 API. Single posts can fall back
to the X syndication CDN. The reader itself uses only the Python standard library;
on a terminal, xq_tui.py draws the same records with rich (agents and pipes get the plain format).

Exit codes: 0 ok, 2 partial, 3 failed, 4 usage, 5 not found.
"""
import argparse
import hashlib
import json
import math
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timezone

UA = "xq/0.1"
TTL = {"get": 1800, "thread": 1800, "replies": 1800, "quotes": 1800,
       "search": 600, "user": 86400, "posts": 900}
TRUNC_TTL = 600  # a syndication-truncated record is retried against fx sooner
EXIT = {"ok": 0, "partial": 2, "failed": 3, "usage": 4, "not_found": 5}
KNOWN_POST = "2107615261893464226"
CONVERSATION_HINT = ("FxTwitter does not page conversations reliably; the first 40 replies sorted by likes "
                     "are what is reachable")
RETRY_404 = (2, 5)  # seconds before the 2nd and 3rd try of an account-backed fx call that answered 404
FX_MAX_COUNT = 100  # FxTwitter answers 400 to a count above 100 (measured 2026-10-25); larger -n pages instead
TOP_STEPS = (500, 100, 20)  # min_faves thresholds tried by `search --top`


_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])")
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean(s, multiline=False):
    """Strip ANSI sequences and C0/C1 controls from upstream text; tabs become spaces, newlines are kept
    only when multiline (callers render them as ↵ or indent them)."""
    s = _ANSI.sub("", str(s)).replace("\r\n", "\n").replace("\u2028", "\n").replace("\u2029", "\n").replace("\t", " ")
    s = _CTRL.sub("", s)
    return s if multiline else s.replace("\n", " ")


class UsageError(Exception):
    pass


class XqError(Exception):
    """Any upstream failure, whatever the backend."""

    def __init__(self, kind, backend, detail="", code=None, retry_after=None):
        detail = clean(detail)
        super().__init__(f"{backend}:{kind}:{detail}")
        self.kind, self.backend, self.detail = kind, backend, detail
        self.code, self.retry_after, self.tried, self.hint = code, retry_after, "", None

    @property
    def reason(self):
        d = self.detail.lower()
        if "suspend" in d:
            return "suspended"
        if "delet" in d:
            return "deleted"
        if self.kind == "protected" or "protected" in d or "private" in d:
            return "protected"
        return "unknown"


# ---------------------------------------------------------------- upstreams

class Client:
    """Base: pacing (1 req/s per backend across processes, claimed in the store), retries, error mapping."""
    name = ""
    timeout = 15
    min_interval = 1.0
    accept = "application/json"

    def __init__(self, store=None, sleep=time.sleep):
        self.store, self.sleep = store, sleep
        self.bytes_in = self.requests = 0

    def _pace(self):
        while self.store:
            wait = self.store.claim(self.name, self.min_interval)
            if not wait:
                return
            self.sleep(wait)

    def _http_error(self, e):
        raw = e.read() or b""
        e.close()
        try:
            detail = str(json.loads(raw).get("message") or "")
        except ValueError:
            detail = raw[:120].decode("utf-8", "replace")
        kind = {404: "not_found", 401: "protected", 403: "protected",
                400: "bad_request"}.get(e.code, "server" if e.code >= 500 else "http")
        return XqError(kind, self.name, detail or str(e.code), e.code)

    def _get(self, url, dest=None, attempts=3):
        last = None
        for attempt in range(attempts):
            self._pace()
            if os.environ.get("XQ_TRACE"):  # benchmark aid: one "epoch backend url" line per upstream request
                with open(os.path.expanduser(os.environ["XQ_TRACE"]), "a") as f:
                    f.write(f"{time.time():.3f} {self.name} {url.split('?')[0]}\n")
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": self.accept})
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    if dest:  # stream to disk: videos do not fit comfortably in memory
                        with open(dest + ".part", "wb") as f:
                            shutil.copyfileobj(r, f)
                        os.replace(dest + ".part", dest)
                        body = b""
                    else:
                        body = r.read()
                self.requests += 1
                self.bytes_in += len(body) or (os.path.getsize(dest) if dest else 0)
                return body
            except urllib.error.HTTPError as e:
                self.requests += 1
                if e.code == 429:
                    ra = e.headers.get("Retry-After", "")
                    ra = int(ra) if ra.isdigit() else None
                    if ra is not None and ra <= 5 and attempt < attempts - 1:
                        self.sleep(ra)
                        continue
                    raise XqError("rate_limited", self.name, "429", 429, ra)
                last = self._http_error(e)
                if last.kind != "server":
                    raise last
            except (TimeoutError, socket.timeout):
                last = XqError("timeout", self.name, "timeout")
            except urllib.error.URLError as e:
                timed = isinstance(e.reason, (TimeoutError, socket.timeout))
                last = XqError("timeout" if timed else "network", self.name, str(e.reason))
            if attempt < attempts - 1:
                self.sleep(2 ** attempt)  # 1 s, then 2 s: only 5xx and timeouts get here
        raise last

    def _json(self, url, attempts=3):
        try:
            return json.loads(self._get(url, attempts=attempts))
        except ValueError:
            raise XqError("parse", self.name, "response is not JSON")


class FxClient(Client):
    name = "fx"
    base = "https://api.fxtwitter.com/2"

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.base = os.environ.get("XQ_FX_BASE") or self.base

    def _once(self, path, params, attempts):
        q = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
        d = self._json(self.base + path + ("?" + q if q else ""), attempts)
        code = d.get("code", 200) if isinstance(d, dict) else 200
        if code != 200:
            kind = {404: "not_found", 401: "protected", 403: "protected", 400: "bad_request"}.get(code, "server")
            raise XqError(kind, self.name, str(d.get("message") or code), code)
        return d

    def call(self, path, acct=True, need=None, attempts=3, ladder=RETRY_404, **params):
        """Everything but /status is served by FxEmbed's pool of X accounts, which answers 404 (or an empty
        profile/thread) for live objects now and then: retry those after 2 s and 5 s, then give up as unconfirmed.
        `attempts` bounds the transport tries (timeouts, 5xx) of one request."""
        for delay in (*ladder, None) if acct else (None,):
            try:
                d = self._once(path, params, attempts)
                if need and not d.get(need):
                    raise XqError("not_found", self.name, f"empty {need}", 404)
                return d
            except XqError as e:
                if not acct or e.kind != "not_found":
                    raise
                if delay is None:
                    raise XqError("upstream_404_unconfirmed", self.name, f"{path}: {e.detail}", 404)
                self.sleep(delay)

    def status(self, pid):
        return self.call(f"/status/{pid}", acct=False)

    def thread(self, pid):
        return self.call(f"/thread/{pid}", need="thread")

    def conversation(self, pid, sort, cursor=None):
        return self.call(f"/conversation/{pid}", ranking_mode="recency" if sort == "recent" else "likes", cursor=cursor)

    def quotes(self, pid, count, cursor=None):
        return self.call(f"/status/{pid}/quotes", count=count, cursor=cursor)

    def profile(self, handle):
        return self.call(f"/profile/{handle}", need="user")

    def statuses(self, handle, count, cursor=None, replies=False):
        return self.call(f"/profile/{handle}/statuses", count=count, cursor=cursor, with_replies="1" if replies else None)

    def search(self, q, count, cursor=None):
        # fail fast: a dead search (timeouts, or 11 s 404s) must hand over to the session fallback, not burn 90 s
        return self.call("/search", attempts=2, ladder=(2,), q=q, count=count, cursor=cursor)


_B36 = "0123456789abcdefghijklmnopqrstuvwxyz"


def js_base36(x):
    """Number.prototype.toString(36) for x > 0, ported from V8's DoubleToRadixCString."""
    integer = math.floor(x)
    fraction = x - integer
    delta = max(0.5 * (math.nextafter(x, math.inf) - x), 5e-324)
    digits = []
    if fraction >= delta:
        while True:
            fraction *= 36
            delta *= 36
            d = int(fraction)
            digits.append(d)
            fraction -= d
            if fraction > 0.5 or (fraction == 0.5 and d & 1):
                if fraction + delta > 1:  # round up, carrying into earlier digits
                    while True:
                        if not digits:
                            integer += 1
                            break
                        d = digits.pop()
                        if d + 1 < 36:
                            digits.append(d + 1)
                            break
                    break
            if not fraction >= delta:
                break
    head = ""
    while integer > 0:
        integer, r = divmod(integer, 36)
        head = _B36[r] + head
    return (head or "0") + ("." + "".join(_B36[d] for d in digits) if digits else "")


def syn_token(pid):
    """((Number(id)/1e15)*Math.PI).toString(36) with every '0' and '.' removed."""
    return re.sub(r"[0.]", "", js_base36(float(int(pid)) / 1e15 * math.pi))


class SyndicationClient(Client):
    name = "syn"
    base = "https://cdn.syndication.twimg.com/tweet-result"

    def tweet(self, pid):
        query = urllib.parse.urlencode({"id": pid, "lang": "en", "token": syn_token(pid)})
        body = self._get(f"{self.base}?{query}")
        if not body.strip():
            raise XqError("not_found", self.name, "empty body", 404)
        try:
            d = json.loads(body)
        except ValueError:
            raise XqError("parse", self.name, "response is not JSON")
        if not d:
            raise XqError("not_found", self.name, "empty object", 404)
        if d.get("__typename") == "TweetTombstone":
            text = ((d.get("tombstone") or {}).get("text") or {}).get("text") or "tombstone"
            raise XqError("not_found", self.name, text, 404)
        return d


class MediaClient(Client):
    """Downloads post images and video from the X media CDN."""
    name = "media"
    accept = "*/*"
    timeout = 60

    def download(self, url, dest):
        self._get(url, dest)
        return os.path.getsize(dest)


# The extractor runs in a logged-in search page. `shell` is the page text outside
# the posts, where login walls, rate-limit banners and "No results" appear.
EXTRACT = r"""
(() => {
  const all = (root, s) => Array.from(root.querySelectorAll(s));
  const sel = (root, s) => root.querySelector(s);
  const articles = all(document, 'article[data-testid="tweet"]');
  const num = (s) => {
    const m = (s || '').trim().replace(/,/g, '').match(/^([\d.]+)\s*([KMB])?$/i);
    return m ? Math.round(parseFloat(m[1]) * ({ k: 1e3, m: 1e6, b: 1e9 }[(m[2] || '').toLowerCase()] || 1)) : null;
  };
  const metric = (a, testid) => {
    const el = sel(a, `[data-testid="${testid}"]`);
    if (!el) return null;
    const spans = all(el, 'span').map((s) => s.textContent.trim()).filter((t) => /^[\d.,]+[KMB]?$/i.test(t));
    return spans.length ? num(spans[spans.length - 1]) : 0;  // X prints a count only when it is above zero
  };
  const posts = articles.map((a) => {
    const textEl = sel(a, '[data-testid="tweetText"]');
    const timeEl = sel(a, 'time[datetime]');
    const link = timeEl ? timeEl.closest('a[href*="/status/"]') : null;
    const href = link ? link.getAttribute('href') : null;
    const idm = href ? href.match(/\/status\/(\d+)/) : null;
    const user = sel(a, '[data-testid="User-Name"]');
    const names = user ? all(user, 'a[href^="/"]').map((x) => x.textContent.trim()) : [];
    const ctx = sel(a, '[data-testid="socialContext"]');
    const rep = a.innerText.match(/Replying to\s+@(\w+)/);
    const viewsEl = sel(a, 'a[href*="/analytics"]');
    return {
      id: idm ? idm[1] : null,
      permalink: href ? 'https://x.com' + href.replace(/\/analytics.*$/, '') : null,
      author_handle: names.find((h) => h.startsWith('@')) || null,
      author_name: names.find((h) => !h.startsWith('@')) || null,
      text: textEl ? textEl.innerText : '',
      lang: textEl ? textEl.getAttribute('lang') : null,
      posted_at: timeEl ? timeEl.getAttribute('datetime') : null,
      social_context: ctx ? ctx.textContent.trim() : null,
      reply_to: rep ? rep[1] : null,
      is_promoted: /Promoted/i.test(a.innerText.slice(0, 120)),
      show_more: !!sel(a, '[data-testid="tweet-text-show-more-link"]'),
      media: [...new Set(all(a, 'img[src*="pbs.twimg.com/media"], img[src*="pbs.twimg.com/amplify_video_thumb"], img[src*="pbs.twimg.com/ext_tw_video_thumb"]').map((i) => i.getAttribute('src')).filter(Boolean))],
      counts: { reply: metric(a, 'reply'), repost: metric(a, 'retweet'), like: metric(a, 'like'), bookmark: metric(a, 'bookmark') },
      views: viewsEl ? (viewsEl.textContent.match(/([\d.,]+[KMB]?)/) || [null])[0] : null
    };
  });
  let shell = document.body.innerText;
  articles.forEach((a) => { shell = shell.replace(a.innerText, ''); });
  return { articles: articles.length, posts, url: location.href, shell: shell.slice(0, 800) };
})()
"""
COUNT_JS = """document.querySelectorAll('article[data-testid="tweet"]').length"""
SESSION_FALLBACK = {"timeout", "network", "server", "parse", "not_found", "upstream_404_unconfirmed"}  # fx failures that try the session


def xq_home():
    return os.path.expanduser(os.environ.get("XQ_HOME") or "~/.local/share/xq")


LOCK_PATH = os.environ.get("XQ_BROWSER_LOCK") or os.path.join(xq_home(), "browser.lock")
EDGE_PORT_FILE = os.environ.get("XQ_EDGE_PORT_FILE")
UNAVAILABLE_MARKERS = ("cdp websocket connect failed", "failed to connect", "connection refused", "econnrefused",
                       "devtoolsactiveport", "unable to connect", "socket hang up")


class BrowserUseClient:
    """Attach agent-browser to an existing browser over CDP.

    The endpoint must be set explicitly with XQ_CDP_URL or XQ_EDGE_PORT_FILE.
    A private tab is pinned for each read, then closed. Runs are serialized
    with a lock in XQ_HOME. No browser or background service is started."""
    name = "session"
    SESSION = "xq"

    def __init__(self, runner=None, binary=None, port_file=None):
        self._runner, self._binary, self._port_file = runner or self._subprocess, binary, port_file
        self._started, self._bound = {}, ""

    def _cdp(self):
        """Explicit CDP URL, or an explicitly configured DevToolsActivePort file."""
        configured = os.environ.get("XQ_CDP_URL")
        if configured:
            if not configured.startswith(("ws://", "wss://")):
                raise XqError("unavailable", self.name, "XQ_CDP_URL must be a ws:// or wss:// URL")
            return configured
        path = self._port_file or EDGE_PORT_FILE
        if not path:
            raise XqError("unavailable", self.name, "set XQ_CDP_URL or XQ_EDGE_PORT_FILE to attach to a browser")
        try:
            with open(path, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except OSError:
            raise XqError("unavailable", self.name, f"{path} is missing; xq never starts a browser")
        port = lines[0].strip() if lines else ""
        route = lines[1].strip() if len(lines) > 1 else ""
        if not port.isdigit() or not route.startswith("/devtools/browser/"):
            raise XqError("unavailable", self.name, f"{path} does not hold a port and a /devtools/browser/ path")
        return f"ws://127.0.0.1:{port}{route}"

    def _env(self):
        """Those three come as flags, and the version check would fetch release notes on every call."""
        env = {k: v for k, v in os.environ.items()
               if k not in ("AGENT_BROWSER_SESSION", "AGENT_BROWSER_CDP", "AGENT_BROWSER_PIN_TAB")}
        env["AGENT_BROWSER_NO_VERSION_CHECK"] = "1"
        # Keep the explicit browser attachment alive between commands.
        env.setdefault("AGENT_BROWSER_IDLE_TIMEOUT_MS", "0")
        return env

    @staticmethod
    def _subprocess(command, code, env, timeout):
        try:
            import fcntl
            os.makedirs(os.path.dirname(LOCK_PATH), exist_ok=True)
            lock = open(LOCK_PATH, "a")
            fcntl.flock(lock, fcntl.LOCK_EX)
        except (ImportError, OSError):
            lock = None
        try:
            p = subprocess.run(command, input=code, capture_output=True, text=True, env=env, timeout=timeout,
                               encoding="utf-8", errors="replace")
            return p.returncode, p.stdout or "", p.stderr or ""
        finally:
            if lock:
                lock.close()

    def _ab(self, args, timeout=60, attach=True, pin=True, session=None):
        """One `agent-browser` call: stdout, or the `data` object of a --json answer. A 403 attach is retried once."""
        command = [self._binary or shutil.which("agent-browser") or "agent-browser", "--session", session or self.SESSION]
        if attach:
            command += ["--cdp", self._cdp()] + (["--pin-tab"] if pin else [])
        command += args
        for attempt in (1, 2):
            try:
                rc, out, err = self._runner(command, "", self._env(), timeout)
            except subprocess.TimeoutExpired:
                raise XqError("timeout", self.name, f"agent-browser did not answer {' '.join(args)} in {timeout} s")
            except OSError as e:
                raise XqError("unavailable", self.name, f"agent-browser cannot run: {e}")
            start = out.find("{")
            try:
                doc = json.loads(out[start:]) if start >= 0 else None
            except ValueError:
                doc = None
            if isinstance(doc, dict):
                if doc.get("success"):
                    return doc.get("data") or {}
            elif rc == 0:
                return out
            text = str((doc or {}).get("error") or "").strip() or (err or out).strip()
            refused = "403" in text and "connect" in text.lower()
            if attempt == 1 and refused:
                continue
            tail = text[-200:] or f"exit {rc}"
            if refused or any(m in text.lower() for m in UNAVAILABLE_MARKERS):
                raise XqError("unavailable", self.name, tail)
            raise XqError("error", self.name, f"agent-browser {args[0]} failed: {tail}")

    def connected(self):
        """True when the configured browser answers; a missing endpoint is False.

        The unpinned tab-list probe opens nothing and reuses one named session.
        """
        try:
            self._cdp()
        except XqError:
            return False
        try:
            return isinstance(self._ab(["tab", "list", "--json"], timeout=20, pin=False), dict)
        except XqError:
            return False

    def _bind(self, tab):
        """Bind the session to `tab`: `tab <id>` moves the pinned tab, and one that exists is never duplicated."""
        if self._bound != tab:
            self._ab(["tab", tab], pin=False)
            self._bound = tab

    def start(self):
        """Open a private tab for this client and return its target id."""
        self._ab(["tab", "new", "about:blank", "--json"], timeout=90)
        pages = [t for t in self._ab(["tab", "list", "--json"]).get("tabs") or []
                 if t.get("targetId") and t.get("type", "page") == "page"]
        tab = next((t["targetId"] for t in pages if t.get("active")), pages[-1]["targetId"] if pages else "")
        if not tab:
            raise XqError("error", self.name, "agent-browser opened no tab")
        self._started[tab], self._bound = True, tab  # `open` left the session pinned to the tab it made
        return tab

    def navigate(self, tab, url, timeout=120):
        if (self._ab(["get", "url", "--json"], timeout=30).get("url") or "") != url:
            self._bind(tab)  # the session is pinned to its own tab, so `open` navigates only this one
            self._ab(["open", url, "--json"], timeout=timeout)

    def evaluate(self, tab, js, timeout=45):
        """The value of a JS expression. agent-browser 0.43 `eval` has no --timeout flag (it ran "40000" as JS), so the subprocess timeout bounds it."""
        self._bind(tab)
        value = self._ab(["eval", js, "--json"], timeout=timeout)
        if not isinstance(value, dict):
            return value
        if "unserializable" in value:  # undefined, NaN, a BigInt: what JSON cannot carry
            serialized = str(value.get("unserializable"))
            return None if serialized == "undefined" else serialized
        return value.get("result")

    def scroll(self, tab, dy):
        self._bind(tab)
        self._ab(["scroll", "down" if dy >= 0 else "up", str(abs(int(dy)))], timeout=60)

    def stop(self, tab):
        """Close a tab this client started (never any other) and check that it is gone; one retry."""
        if tab not in self._started:
            return
        for _ in range(2):
            self._bind(tab)  # `tab close` closes the tab the session is bound to
            try:
                self._ab(["tab", "close"], timeout=60)
            except XqError:
                pass
            if tab not in {t.get("targetId") for t in self._ab(["tab", "list", "--json"]).get("tabs") or []}:
                self._started.pop(tab, None)
                self._bound = ""
                return


class SessionClient:
    """Optional logged-in browser fallback for failed searches.

    This uses the configured X account, so navigation and scroll operations are
    paced, capped per UTC day, and paused after a login wall or rate limit.
    State is stored in session.db under XQ_HOME. The browser is never started,
    and each tab opened by this client is closed afterward.
    """
    name = "session"
    GAP, DAILY_CAP, COOLDOWN, SHELL_WAIT, MAX_OPS = 8.0, 150, 6 * 3600, 20, 6
    BREAKER_FAILS, BREAKER_WINDOW = 2, 600  # fx search circuit breaker: 2 failures in a row skip fx for 10 minutes

    def __init__(self, store, browser=None, sleep=time.sleep):
        self._store, self._browser, self.sleep = store, browser, sleep

    @property
    def browser(self):
        if self._browser is None:  # built on first use, so the other verbs never look for agent-browser
            self._browser = BrowserUseClient()
        return self._browser

    @property
    def store(self):
        if isinstance(self._store, str):  # a path: opened on first use, so the other verbs never touch it
            self._store = Store(self._store)
        return self._store

    def _day(self):
        return "session_ops:" + datetime.fromtimestamp(time.time(), timezone.utc).strftime("%Y-%m-%d")

    def cooldown(self):
        """(until_epoch, reason) while a cool-down is running, else (0, None)."""
        try:
            doc = json.loads(self.store.kv_get("session_cooldown") or "{}")
        except ValueError:
            doc = {}
        return (doc["until"], doc.get("reason")) if doc.get("until", 0) > time.time() else (0, None)

    def _cool(self, reason):
        self.store.kv_set("session_cooldown", json.dumps({"until": time.time() + self.COOLDOWN, "reason": reason}))

    def _trip(self, kind, reason):
        self._cool(reason)
        raise XqError(kind, self.name, f"{reason}: session backend paused for {self.COOLDOWN // 3600} h")

    def connected(self):
        return self.browser.connected()

    def state(self):
        until, reason = self.cooldown()
        return {"connected": self.connected(), "cooldown_until": until, "reason": reason,
                "today": int(self.store.kv_get(self._day()) or 0), "cap": self.DAILY_CAP}

    def breaker(self):
        """(consecutive fx search failures, epoch until which fx search is skipped) from the shared store."""
        try:
            doc = json.loads(self.store.kv_get("fx_search_breaker") or "{}")
        except ValueError:
            doc = {}
        return doc.get("fails", 0), doc.get("open_until", 0)

    def breaker_note(self, ok):
        """Record one fx search outcome: a success closes the breaker, the 2nd failure in a row (or any failure of
        the half-open probe after the window) opens it for BREAKER_WINDOW seconds."""
        fails = 0 if ok else self.breaker()[0] + 1
        until = time.time() + self.BREAKER_WINDOW if fails >= self.BREAKER_FAILS else 0
        self.store.kv_set("fx_search_breaker", json.dumps({"fails": fails, "open_until": until}))

    def _guard(self):
        until, reason = self.cooldown()
        if until:
            raise XqError("cooldown", self.name, f"until {iso(until)} ({reason})")
        if int(self.store.kv_get(self._day()) or 0) >= self.DAILY_CAP:
            raise XqError("cap", self.name, f"{self.DAILY_CAP} navigations/scrolls already used today")
        if not self.connected():
            raise XqError("unavailable", self.name, "agent-browser has no connected browser (xq never starts one)")

    def _op(self):
        """Claim one navigation or scroll: wait out the gap, then count it against today's cap."""
        if int(self.store.kv_get(self._day()) or 0) >= self.DAILY_CAP:
            raise XqError("cap", self.name, f"{self.DAILY_CAP} navigations/scrolls already used today")
        while True:
            wait = self.store.claim("session", self.GAP)
            if not wait:
                break
            self.sleep(wait)
        if not self.store.bump(self._day(), self.DAILY_CAP):
            raise XqError("cap", self.name, f"{self.DAILY_CAP} navigations/scrolls already used today")

    def _eval(self, sid, js, timeout=45):
        return self.browser.evaluate(sid, js, timeout)

    def _start(self):
        return self.browser.start()

    def _stop(self, sid):
        """Close the tab this client opened (never another one). A tab that will not close must not hide the
        rows that were already read, so a failure here is swallowed: the next run's start opens a new tab."""
        try:
            self.browser.stop(sid)
        except XqError:
            pass

    def _wait(self, sid, seconds):
        """Poll the article count until it is above zero and has stopped changing: waits on content, not the clock.
        A poll that hangs or fails while X is still rendering counts as "not ready yet" (a busy page answered
        `evaluate` only after 30 s in testing), and the deadline is wall time because one hung poll costs 10 s."""
        end, last, stable = time.time() + seconds, 0, 0
        while time.time() < end:
            try:
                n = self._eval(sid, COUNT_JS, 10)
            except XqError:
                n = 0
            n = n if isinstance(n, int) else 0
            stable = stable + 1 if n and n == last else 0
            if stable >= 2:
                return n
            last = n
            self.sleep(0.5)
        return last

    def _classify_empty(self, page):
        """No articles after the wait: a login wall, a rate limit or an empty shell stop the backend for COOLDOWN."""
        shell = page.get("shell") or ""
        if re.search(r"/i/flow/login|/login", page.get("url") or "") or re.search(r"Sign in|Log in|Create account", shell, re.I):
            self._trip("login_wall", "login wall")
        if re.search(r"rate limit", shell, re.I):
            self._trip("rate_limit", "rate-limit message")
        if not re.search(r"No results for", shell, re.I):
            self._trip("empty_shell", f"empty feed shell after {self.SHELL_WAIT} s")

    def search(self, q, want):
        """Raw DOM rows of the live search for `q`: one navigation, then scrolls until `want` rows or no news."""
        self._guard()
        sid, rows, dead = None, {}, 0
        try:
            sid = self._start()
            self._op()
            self.browser.navigate(sid, "https://x.com/search?q=" + urllib.parse.quote(q, safe="") + "&src=typed_query&f=live", 120)
            self._wait(sid, self.SHELL_WAIT)
            for i in range(self.MAX_OPS):
                page = self._eval(sid, EXTRACT) or {}
                if not page.get("articles") and not rows:
                    self._classify_empty(page)
                    break
                if re.search(r"rate limit", page.get("shell") or "", re.I):
                    if not rows:
                        self._trip("rate_limit", "rate-limit message")
                    self._cool("rate-limit message")
                    break
                fresh = [p for p in page.get("posts", []) if p.get("id") and not p.get("is_promoted") and p["id"] not in rows]
                rows.update({p["id"]: p for p in fresh})
                dead = 0 if fresh else dead + 1
                if len(rows) >= want or dead >= 2 or i == self.MAX_OPS - 1:
                    break
                self._op()
                self.browser.scroll(sid, 1400)
                self._wait(sid, 6)
            return list(rows.values())
        finally:
            if sid:
                self._stop(sid)


# ------------------------------------------------------------- normalization

def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_date(s):
    for fmt in ("%a %b %d %H:%M:%S %z %Y", "%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(s, fmt).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        except (ValueError, TypeError):
            pass
    return None


def article_blocks(art):
    return ((art or {}).get("content") or {}).get("blocks") or []


def article_words(art):
    blocks = article_blocks(art)
    return sum(len(b.get("text", "").split()) for b in blocks) if blocks else None


def best_mp4(variants):
    mp4 = [v for v in variants if "mp4" in str(v.get("container") or v.get("content_type") or "")]
    return max(mp4, key=lambda v: v.get("bitrate") or 0).get("url") if mp4 else None


def fx_media(m):
    out = []
    for it in (m or {}).get("all") or [*((m or {}).get("photos") or []), *((m or {}).get("videos") or [])]:
        kind = it.get("type")
        if kind in ("video", "gif"):
            out.append({"type": kind, "url": it.get("url"), "duration": it.get("duration"), "width": it.get("width"),
                        "height": it.get("height"), "best_mp4": best_mp4(it.get("formats") or []) or it.get("url")})
        elif kind == "photo":
            out.append({"type": "photo", "url": it.get("url"), "duration": None, "width": it.get("width"),
                        "height": it.get("height"), "best_mp4": None})
    ext = (m or {}).get("external")
    if ext:
        out.append({"type": "external", "url": ext.get("url"), "duration": None, "width": ext.get("width"),
                    "height": ext.get("height"), "best_mp4": None})
    return out


def blank_record(pid, now, src):
    keys = ("url handle name created_at lang likes reposts replies quotes views bookmarks reply_to_id "
            "reply_to_handle quote_id reposted_by article community_note").split()
    r = {"id": str(pid), **dict.fromkeys(keys), "text": "", "truncated": False, "is_long": False, "media": [],
         "src": src, "fetched_at": iso(now)}
    return r


def sane(r):
    """Sanitize every upstream string a record carries (see clean)."""
    for k in ("name", "handle", "reply_to_handle", "reposted_by"):
        r[k] = r[k] and clean(r[k])
    r["text"] = clean(r["text"], multiline=True)
    r["community_note"] = r["community_note"] and clean(r["community_note"], multiline=True)
    if r["article"]:
        r["article"]["title"] = clean(r["article"]["title"] or "")
    return r


def norm_fx(p, now=None):
    now = now or time.time()
    a, rep = p.get("author") or {}, p.get("replying_to")
    r = blank_record(p["id"], now, "fx")
    art = p.get("article")
    note = p.get("community_note")
    if isinstance(note, dict):
        note = note.get("text") or note.get("summary") or json.dumps(note, ensure_ascii=False)
    r.update(url=p.get("url"), handle=a.get("screen_name"), name=a.get("name"), text=p.get("text") or "",
             created_at=iso(p["created_timestamp"]) if p.get("created_timestamp") else parse_date(p.get("created_at")),
             lang=p.get("lang"), likes=p.get("likes"), reposts=p.get("reposts"), replies=p.get("replies"),
             quotes=p.get("quotes"), views=p.get("views"), bookmarks=p.get("bookmarks"),
             reply_to_id=rep.get("status") if isinstance(rep, dict) else None,
             reply_to_handle=rep.get("screen_name") if isinstance(rep, dict) else rep,
             quote_id=(p.get("quote") or {}).get("id"), is_long=bool(p.get("is_note_tweet")),
             reposted_by=(p.get("reposted_by") or {}).get("screen_name"), media=fx_media(p.get("media")),
             article={"title": art.get("title"), "words": article_words(art)} if art else None,
             community_note=note or None)
    return sane(r)


def norm_syn(d, now=None):
    now = now or time.time()
    u = d.get("user") or {}
    text, ents = d.get("text") or "", d.get("entities") or {}
    for m in ents.get("media") or []:
        text = text.replace(m.get("url", "\0"), "")
    for e in ents.get("urls") or []:
        text = text.replace(e["url"], e.get("expanded_url") or e["url"])
    art = d.get("article")
    media = []
    for m in d.get("mediaDetails") or []:
        info, orig = m.get("video_info") or {}, m.get("original_info") or {}
        kind = {"video": "video", "animated_gif": "gif", "photo": "photo"}.get(m.get("type"))
        if kind:
            media.append({"type": kind, "url": m.get("media_url_https"),
                          "duration": (info.get("duration_millis") or 0) / 1000 or None,
                          "width": orig.get("width"), "height": orig.get("height"),
                          "best_mp4": best_mp4(info.get("variants") or []) if kind != "photo" else None})
    r = blank_record(d["id_str"], now, "syn")
    r.update(url=f"https://x.com/{u.get('screen_name')}/status/{d['id_str']}", handle=u.get("screen_name"),
             name=u.get("name"), text=text.strip(), created_at=parse_date(d.get("created_at")), lang=d.get("lang"),
             likes=d.get("favorite_count"), replies=d.get("conversation_count"), media=media,
             quote_id=(d.get("quoted_tweet") or {}).get("id_str"), is_long=bool(d.get("note_tweet")),
             truncated=bool(d.get("note_tweet") or art),
             reply_to_handle=d.get("in_reply_to_screen_name"), reply_to_id=d.get("in_reply_to_status_id_str"),
             article={"title": art.get("title"), "words": None} if art else None)
    return sane(r)


def parse_count(s):
    """'1.2K' -> 1200 (the DOM prints compact counts); None when it is not a count."""
    m = re.fullmatch(r"([\d.]+)\s*([KMB])?", (s or "").strip().replace(",", ""), re.I)
    return round(float(m.group(1)) * {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[(m.group(2) or "").upper()]) if m else None


def norm_session(p, now=None):
    """A DOM row from the logged-in search page. What the DOM does not show (quotes count, quoted id, article,
    exact reply target id) stays None, and the line prints `-` for it."""
    c, ctx_text = p.get("counts") or {}, p.get("social_context") or ""
    r = blank_record(p["id"], now or time.time(), "session")
    h = (p.get("author_handle") or "").lstrip("@")
    rt = re.fullmatch(r"(.+) reposted", ctx_text)
    r.update(url=p.get("permalink") or f"https://x.com/{h}/status/{p['id']}", handle=h or None, name=p.get("author_name"),
             text=p.get("text") or "", created_at=parse_date(p.get("posted_at")), lang=p.get("lang"),
             likes=c.get("like"), reposts=c.get("repost"), replies=c.get("reply"), bookmarks=c.get("bookmark"),
             views=parse_count(p.get("views")), reply_to_handle=p.get("reply_to"),
             reposted_by=rt.group(1).replace(" ", "") if rt else None,
             truncated=bool(p.get("show_more")), is_long=bool(p.get("show_more")),
             media=[{"type": "video" if "video_thumb" in u else "photo", "url": u, "duration": None, "width": None,
                     "height": None, "best_mp4": None} for u in p.get("media") or []])
    return sane(r)


def norm_user(u, now=None):
    one = lambda v: clean(v) if v else v
    return {"handle": one(u.get("screen_name")), "id": u.get("id"), "name": one(u.get("name")), "followers": u.get("followers"),
            "following": u.get("following"), "posts": u.get("statuses"), "likes": u.get("likes"),
            "verified": bool((u.get("verification") or {}).get("verified")), "joined": parse_date(u.get("joined")),
            "bio": one(u.get("description")), "location": one(u.get("location")),
            "website": one((u.get("website") or {}).get("url")), "protected": bool(u.get("protected")),
            "fetched_at": iso(now or time.time())}


# ------------------------------------------------------------------- parsing

RESERVED = {"i", "home", "search", "explore", "settings", "intent", "share", "hashtag", "messages", "notifications"}


def parse_target(s):
    """Return ('post', id) or ('user', handle) for an id, URL or @handle; else UsageError."""
    s = (s or "").strip()
    if re.fullmatch(r"\d{1,20}", s):
        return "post", s
    if re.fullmatch(r"@[A-Za-z0-9_]{1,15}", s):
        return "user", s[1:]
    if re.match(r"^(https?://)?([\w-]+\.)*(x|twitter|fxtwitter|vxtwitter|fixupx|fixvx)\.com(/|$|\?)", s, re.I):
        u = urllib.parse.urlparse(s if "//" in s else "https://" + s)
        parts = [p for p in u.path.split("/") if p]
        m = re.search(r"/status(?:es)?/(\d{1,20})", u.path)
        if m:
            return "post", m.group(1)
        if parts and parts[0].lower() not in RESERVED and re.fullmatch(r"[A-Za-z0-9_]{1,15}", parts[0]):
            return "user", parts[0]
    raise UsageError(f"cannot parse {s!r}: expected a post id, an x.com/twitter.com URL or an @handle")


def parse_post(s):
    kind, v = parse_target(s)
    if kind != "post":
        raise UsageError(f"{s!r} is a user, this verb needs a post id or URL")
    return v


def parse_user(s):
    kind, v = parse_target(s if s.startswith(("@", "http")) or s.isdigit() else "@" + s)
    if kind != "user":
        raise UsageError(f"{s!r} is a post, this verb needs a handle")
    return v


# ------------------------------------------------------------------- formats

def fmt_n(n, exact=False, floor=10_000):
    """Counts print as exact integers below `floor` (always with exact), else compact: 12.3k, 4.4M."""
    if n is None:
        return "-"
    if exact or n < floor:
        return str(n)
    for div, suf in ((1e3, "k"), (1e6, "M"), (1e9, "B")):
        v = n / div
        s = f"{v:.1f}" if v < 100 else f"{v:.0f}"
        if float(s) < 1000 or suf == "B":
            return s.removesuffix(".0") + suf
    return str(n)


def fmt_age(sec):
    sec = int(sec)
    for lim, div, suf in ((60, 1, "s"), (3600, 60, "m"), (86400, 3600, "h")):
        if sec < lim:
            return f"{sec // div}{suf}"
    return f"{sec // 86400}d"


def fmt_text(text, chars):
    t = (text or "").replace("\r\n", "\n").replace("\n", "↵")
    if chars and len(t) > chars:
        return t[:chars].rstrip() + f"…[+{len(t) - chars}]"
    return t


def flags(r):
    f = []
    vids = [m for m in r["media"] if m["type"] in ("video", "gif")]
    imgs = [m for m in r["media"] if m["type"] == "photo"]
    f += ["+vid"] * bool(vids)
    f += [f"+img{len(imgs)}"] * bool(imgs)
    f += ["+art"] * bool(r["article"])
    f += ["+long"] * bool(r["is_long"])
    f += ["+trunc"] * bool(r["truncated"])
    f += ["+note"] * bool(r["community_note"])
    f += [f"rt:@{r['reposted_by']}"] * bool(r["reposted_by"])
    f += [f"re:@{r['reply_to_handle']}"] * bool(r["reply_to_handle"])
    f += [f"q:{r['quote_id']}"] * bool(r["quote_id"])
    return f


def fmt_line(r, chars=280, exact=False):
    when = (r["created_at"] or "?").replace("T", " ")[:16]
    n = lambda k: fmt_n(r[k], exact)
    head = [r["id"], f"@{r['handle']}", when, f"L{n('likes')}", f"R{n('reposts')}",
            f"C{n('replies')}", f"V{n('views')}", *flags(r)]
    return " ".join(head) + " | " + fmt_text(r["text"], chars)


def fmt_media(m):
    size = f" {m['width']}x{m['height']}" if m.get("width") else ""
    if m["type"] == "video":
        return f"vid {int(round(m['duration']))}s{size}" if m.get("duration") else f"vid{size}"
    return {"gif": "gif", "photo": "img", "external": "ext"}[m["type"]] + size


def get_sublines(r, lookup):
    out = []
    if r["quote_id"]:
        q = lookup(r["quote_id"])
        out.append(f"  > q {q['id']} @{q['handle']}: {fmt_text(q['text'], 0)}" if q else f"  > q {r['quote_id']}")
    if r["media"]:
        out.append("  media: " + " | ".join(fmt_media(m) for m in r["media"]))
    if r["article"]:
        words = f" {r['article']['words']} words" if r["article"].get("words") else ""
        out.append(f"  article: \"{r['article']['title']}\"{words} — xq article {r['id']}")
    if r["community_note"]:
        out.append("  note: " + fmt_text(r["community_note"], 200))
    return out


def fmt_user(u, exact=False):
    n = lambda k: fmt_n(u[k], exact)
    bits = [f"@{u['handle']}", u["name"] or "", f"id={u['id']}", f"F{n('followers')}", f"Fg{n('following')}",
            f"P{n('posts')}", f"joined={(u['joined'] or '?')[:10]}"] + ["verified"] * u["verified"] + ["protected"] * u["protected"]
    tail = [fmt_text(u["bio"], 200), u["location"] and f"loc: {u['location']}", u["website"]]
    return " ".join(b for b in bits if b) + " | " + " | ".join(t for t in tail if t)


def article_markdown(art):
    c = art.get("content") or {}
    ents = {str(e.get("key")): e.get("value") or {} for e in c.get("entityMap") or []}
    out, n = [f"# {clean(art.get('title') or '')}", ""], 0
    for b in c.get("blocks") or []:
        t, kind = clean(b.get("text", ""), True), b.get("type")
        n = n + 1 if kind == "ordered-list-item" else 0
        if kind == "atomic":
            for rng in b.get("entityRanges") or []:
                e = ents.get(str(rng.get("key")), {})
                out.append(clean((e.get("data") or {}).get("markdown") or ("---" if e.get("type") == "DIVIDER" else "[embedded media]"), True))
        else:
            prefix = {"header-one": "# ", "header-two": "## ", "header-three": "### ", "unordered-list-item": "- ",
                      "ordered-list-item": f"{n}. ", "blockquote": "> "}.get(kind, "")
            out.append(prefix + t)
        if kind not in ("unordered-list-item", "ordered-list-item"):
            out.append("")
    return "\n".join(out).strip()


# --------------------------------------------------------------------- store

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts(id TEXT PRIMARY KEY, url TEXT, handle TEXT, name TEXT, created_at TEXT, text TEXT,
  truncated INT, is_long INT, lang TEXT, likes INT, reposts INT, replies INT, quotes INT, views INT, bookmarks INT,
  reply_to_id TEXT, reply_to_handle TEXT, quote_id TEXT, reposted_by TEXT, media TEXT, article TEXT, community_note TEXT,
  src TEXT, fetched_at TEXT, fetched_ts REAL);
CREATE TABLE IF NOT EXISTS raw(id TEXT, src TEXT, fetched_at TEXT, sha1 TEXT, blob BLOB);
CREATE INDEX IF NOT EXISTS raw_id ON raw(id);
CREATE TABLE IF NOT EXISTS pacing(key TEXT PRIMARY KEY, next_at REAL);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, val TEXT);
CREATE TABLE IF NOT EXISTS users(handle TEXT PRIMARY KEY, json TEXT, fetched_ts REAL);
CREATE TABLE IF NOT EXISTS listings(key TEXT PRIMARY KEY, ids TEXT, cursor TEXT, fetched_ts REAL);
CREATE TABLE IF NOT EXISTS cursors(handle TEXT PRIMARY KEY, verb TEXT, args TEXT, cursor TEXT);
"""
COLS = ("id url handle name created_at text truncated is_long lang likes reposts replies quotes views bookmarks "
        "reply_to_id reply_to_handle quote_id reposted_by media article community_note src fetched_at").split()


class Store:
    def __init__(self, path, now=time.time):
        if path != ":memory:":
            os.makedirs(os.path.dirname(path), exist_ok=True)
        self.path, self.now = path, now
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA busy_timeout=10000")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        try:
            self.db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS posts_fts USING fts5(id UNINDEXED, text, handle)")
            self.fts = True
        except sqlite3.OperationalError:
            self.fts = False

    def save_post(self, rec, raw, replace=True):
        if not replace and self.db.execute("SELECT 1 FROM posts WHERE id=?", (rec["id"],)).fetchone():
            return
        vals = [json.dumps(rec[c], ensure_ascii=False) if c in ("media", "article") else rec[c] for c in COLS]
        self.db.execute(f"INSERT OR REPLACE INTO posts({','.join(COLS)},fetched_ts) VALUES({','.join('?' * (len(COLS) + 1))})",
                        [*vals, self.now()])
        text = json.dumps(raw, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        sha = hashlib.sha1(text).hexdigest()
        last = self.db.execute("SELECT sha1 FROM raw WHERE id=? ORDER BY rowid DESC LIMIT 1", (rec["id"],)).fetchone()
        if not last or last[0] != sha:  # append-only evidence: a new version only when the upstream bytes changed
            self.db.execute("INSERT INTO raw VALUES(?,?,?,?,?)", (rec["id"], rec["src"], iso(self.now()), sha, zlib.compress(text)))
        if self.fts:
            self.db.execute("DELETE FROM posts_fts WHERE id=?", (rec["id"],))
            self.db.execute("INSERT INTO posts_fts(id,text,handle) VALUES(?,?,?)", (rec["id"], rec["text"], rec["handle"]))
        self.db.commit()

    def claim(self, key, interval):
        """Atomically try to start a request for `key` now. Returns 0 when claimed (next_at moves to now+interval),
        else the seconds to sleep, outside the transaction, before trying again. The gap between two claims is
        therefore at least `interval` in real time, whatever the scheduler does to a sleeping process."""
        now = time.time()
        self.db.execute("BEGIN IMMEDIATE")
        row = self.db.execute("SELECT next_at FROM pacing WHERE key=?", (key,)).fetchone()
        nxt = row[0] if row else 0
        if now >= nxt:
            self.db.execute("INSERT OR REPLACE INTO pacing VALUES(?,?)", (key, now + interval))
        self.db.commit()
        return 0 if now >= nxt else nxt - now

    def kv_get(self, key):
        row = self.db.execute("SELECT val FROM kv WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def kv_set(self, key, val):
        self.db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (key, str(val)))
        self.db.commit()

    def bump(self, key, limit):
        """Atomically add 1 to the counter `key` unless it already reached `limit`; False when it did."""
        self.db.execute("BEGIN IMMEDIATE")
        row = self.db.execute("SELECT val FROM kv WHERE key=?", (key,)).fetchone()
        n = int(row[0]) if row else 0
        if n < limit:
            self.db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (key, str(n + 1)))
        self.db.commit()
        return n < limit

    def _rec(self, row):
        r = dict(zip(COLS, row))
        r["media"], r["article"] = json.loads(r["media"] or "[]"), json.loads(r["article"]) if r["article"] else None
        r["truncated"], r["is_long"] = bool(r["truncated"]), bool(r["is_long"])
        return r, row[len(COLS)]

    def post(self, pid):
        row = self.db.execute(f"SELECT {','.join(COLS)},fetched_ts FROM posts WHERE id=?", (pid,)).fetchone()
        return self._rec(row) if row else (None, None)

    def posts(self, ids):
        got = [self.post(i) for i in ids]
        return None if any(r is None for r, _ in got) else got

    def versions(self, pid):
        """Every stored upstream version of a post, oldest first: (src, fetched_at, sha1, parsed JSON, bytes)."""
        rows = self.db.execute("SELECT src,fetched_at,sha1,blob FROM raw WHERE id=? ORDER BY rowid", (pid,)).fetchall()
        return [(src, at, sha, json.loads(zlib.decompress(blob)), len(blob)) for src, at, sha, blob in rows]

    def raw(self, pid):
        v = self.versions(pid)
        return v[-1][3] if v else None

    def find(self, query, limit):
        if self.fts:
            match = " ".join('"%s"' % t for t in re.findall(r"\w+", query))
            if not match:
                return []
            rows = self.db.execute("SELECT posts.id FROM posts_fts JOIN posts ON posts.id=posts_fts.id "
                                   "WHERE posts_fts MATCH ? ORDER BY rank LIMIT ?", (match, limit))
        else:
            rows = self.db.execute("SELECT id FROM posts WHERE text LIKE ? OR handle LIKE ? LIMIT ?",
                                   (f"%{query}%", f"%{query}%", limit))
        return [self.post(i)[0] for (i,) in rows.fetchall()]

    def listing(self, key):
        row = self.db.execute("SELECT ids,cursor,fetched_ts FROM listings WHERE key=?", (key,)).fetchone()
        return (json.loads(row[0]), row[1], row[2]) if row else None

    def save_listing(self, key, ids, cursor):
        self.db.execute("INSERT OR REPLACE INTO listings VALUES(?,?,?,?)", (key, json.dumps(ids), cursor, self.now()))
        self.db.commit()

    def user(self, handle):
        row = self.db.execute("SELECT json,fetched_ts FROM users WHERE handle=?", (handle.lower(),)).fetchone()
        return (json.loads(row[0]), row[1]) if row else (None, None)

    def save_user(self, u):
        self.db.execute("INSERT OR REPLACE INTO users VALUES(?,?,?)", (u["handle"].lower(), json.dumps(u, ensure_ascii=False), self.now()))
        self.db.commit()

    def cursor_handle(self, verb, args, cursor):
        a = json.dumps(args, sort_keys=True)
        h = "@c" + hashlib.sha1(f"{verb}|{a}|{cursor}".encode("utf-8")).hexdigest()[:6]
        self.db.execute("INSERT OR IGNORE INTO cursors VALUES(?,?,?,?)", (h, verb, a, cursor))
        self.db.commit()
        return h

    def cursor(self, handle):
        row = self.db.execute("SELECT verb,args,cursor FROM cursors WHERE handle=?", (handle or "",)).fetchone()
        if not row:
            raise UsageError(f"unknown cursor handle {handle!r}: run the listing verb again to get a fresh @c handle")
        return row[0], json.loads(row[1]), row[2]

    def stats(self):
        n = lambda t: self.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        size = os.path.getsize(self.path) if self.path != ":memory:" else 0
        return {"path": self.path, "posts": n("posts"), "users": n("users"), "listings": n("listings"),
                "cursors": n("cursors"), "fts": "fts5" if self.fts else "like-fallback", "bytes": size}


# ------------------------------------------------------------------ commands

class Ctx:
    def __init__(self, store, fx, syn, now=time.time, media=None, session=None):
        self.store, self.fx, self.syn, self.now, self.media, self.session = store, fx, syn, now, media, session
        self.srcs, self.ages = set(), []

    def hit(self, ts):
        self.srcs.add("cache")
        self.ages.append(self.now() - ts)

    def src(self):
        return "+".join(s for s in ("fx", "syn", "session", "cache") if s in self.srcs) or "none"

    def cache(self):
        return f"hit age={fmt_age(max(self.ages))}" if self.srcs == {"cache"} else "miss"

    def save(self, posts, src="fx", roots=()):
        """Normalize raw upstream posts, store them (plus quoted posts), return records."""
        norm = {"fx": norm_fx, "syn": norm_syn, "session": norm_session}[src]
        recs = []
        for p in posts:
            if not isinstance(p, dict) or not (p.get("id") or p.get("id_str")):
                continue
            r = norm(p, self.now())
            self.store.save_post(r, p)
            recs.append(r)
            qk = {"fx": "quote", "syn": "quoted_tweet"}.get(src)
            if isinstance(p.get(qk), dict) and (p[qk].get("id") or p[qk].get("id_str")):
                self.store.save_post(norm(p[qk], self.now()), p[qk], replace=False)
        for p in roots:
            if isinstance(p, dict) and p.get("id"):
                self.store.save_post(norm_fx(p, self.now()), p)
        if recs:
            self.srcs.add(src)
        return recs

    def fetch_post(self, pid):
        errs = []
        for backend, call in (("fx", lambda: self.fx.status(pid)), ("syn", lambda: self.syn.tweet(pid))):
            try:
                d = call()
                p = d.get("status") or d.get("tweet") if backend == "fx" else d
                if not p:
                    raise XqError("parse", backend, "no post in response")
                return self.save([p], backend)[0]
            except XqError as e:
                errs.append(e)
                if e.kind == "bad_request":  # "tweet ID must be a numeric snowflake": no such post can exist
                    e.kind, e.tried = "not_found", f"{e.backend}:{e.code}"
                    raise e
        # confirmed gone: syndication says so (tombstone or {}), or fx says private; an fx 404 alone is not proof
        confirmed = [e for e in errs if e.kind == "protected" or (e.kind == "not_found" and e.backend == "syn")]
        if confirmed:
            err = max(confirmed, key=lambda e: e.reason != "unknown")
        elif any(e.kind == "not_found" for e in errs):
            err = XqError("upstream_404_unconfirmed", "fx", errs[0].detail, 404)
        else:
            err = errs[-1]
        err.tried = ",".join(f"{e.backend}:{e.code or e.kind}" for e in errs)
        raise err

    def lookup(self, pid):
        return self.store.post(pid)[0]


class Out:
    def __init__(self, cmd, items=None, mode="list", lines=None, **kw):
        self.cmd, self.items, self.mode, self.lines = cmd, items or [], mode, lines or []
        self.status, self.n, self.asked = "ok", len(self.items), None
        self.reason = self.tried = self.hint = self.retry = self.more = self.nf_id = self.empty_hint = None
        self.extra = ""
        self.__dict__.update(kw)


def fresh_post(ctx, a, pid):
    r, ts = (None, None) if a.fresh else ctx.store.post(pid)
    if r and ctx.now() - ts < (TRUNC_TTL if r["truncated"] else TTL["get"]):
        ctx.hit(ts)
        return r
    return ctx.fetch_post(pid)


def cmd_get(ctx, a):
    ids = list(dict.fromkeys(parse_post(t) for t in a.targets))
    recs, gone, errs = [], [], []
    for pid in ids:
        try:
            recs.append(fresh_post(ctx, a, pid))
        except XqError as e:
            (gone if e.kind in ("not_found", "protected") else errs).append((pid, e))
    o = Out("get", recs, "get")
    if len(recs) < len(ids):
        bad = gone + errs
        o.asked = len(ids)
        if not recs and not errs:
            o.status, o.nf_id, o.reason = "not_found", ",".join(p for p, _ in gone), gone[0][1].reason
        elif not recs:
            e = errs[0][1]
            o.status, o.reason, o.tried, o.retry, o.hint = "failed", e.kind, e.tried, e.retry_after, hint_for(e)
        else:
            o.status, o.hint = "partial", "retry the ids that failed with a transient error" if errs else "the other ids were not found"
            o.reason = ",".join(f"{e.reason if e.kind in ('not_found', 'protected') else e.kind}:{p}" for p, e in bad)
    return o


def fetch_list(ctx, a, verb, args, fetch_page, want, max_pages=1, cursor=None, page_size=0, keep=None, src="fx"):
    """Cached, paged listing. Stops at `want` records, at the last page (empty or shorter than page_size) or at
    max_pages. `keep` filters raw posts after the page-size check. Returns (records, next_cursor, partial_error)."""
    key = f"{verb}|{json.dumps(args, sort_keys=True)}|{cursor or ''}"
    hit = None if a.fresh else ctx.store.listing(key)
    if hit and ctx.now() - hit[2] < TTL[verb]:
        got = ctx.store.posts(hit[0])
        if got is not None:
            ctx.hit(hit[2])
            return [r for r, _ in got], hit[1], None
    posts, roots, err, nxt = [], [], None, cursor
    for page in range(max_pages):
        try:
            ps, nxt, rs = fetch_page(nxt)
        except XqError as e:
            if page == 0:
                raise
            err = e
            break
        posts += [p for p in ps if not keep or keep(p)]
        roots += rs
        if len(posts) >= want or not nxt or not ps or len(ps) < page_size:
            break
    ctx.srcs.add(src)  # a request was made even if it came back empty
    recs = list({r["id"]: r for r in ctx.save(posts, src, roots)}.values())
    if not err:
        ctx.store.save_listing(key, [r["id"] for r in recs], nxt)
    return recs, nxt, err


def fx_pages(n):
    """Pages of FX_MAX_COUNT needed to collect n records."""
    return max(1, -(-n // FX_MAX_COUNT))


def results_page(call, pages=None):
    """Adapt an fx call(cursor) returning {results, cursor} to fetch_list's (posts, next, roots); counts pages read."""
    def page(c):
        d = call(c)
        if pages is not None:
            pages.append(1)
        return d.get("results") or [], (d.get("cursor") or {}).get("bottom"), []
    return page


def list_out(ctx, verb, args, recs, nxt, err, want, asked=None, cmd=None):
    o = Out(cmd or verb, recs[:want])
    if nxt and len(recs) == want and not err:  # FxTwitter sends a cursor even on the last page: a short page is the end
        o.more = ctx.store.cursor_handle(verb, args, nxt)
    elif len(recs) > want:
        o.hint = f"upstream pages are larger than -n {want}; raise -n to see the rest"
    if err:
        o.status, o.asked, o.reason, o.retry = "partial", asked or want, err.kind, err.retry_after
        o.hint = CONVERSATION_HINT if verb == "replies" else "later pages failed; retry later"
    if not o.items:
        o.empty_hint = f"no {verb} found; check the id/handle/query or try again later"
    return o


def cmd_thread(ctx, a, cursor=None):
    pid = parse_post(a.target)
    page = lambda c: (lambda d: (d.get("thread") or [], None, []))(ctx.fx.thread(pid))
    recs, nxt, err = fetch_list(ctx, a, "thread", {"id": pid}, page, 10**6)
    o = list_out(ctx, "thread", {"id": pid}, recs, nxt, err, 10**6)
    o.mode = "get"  # quoted posts and media under each post, like get
    return o


def cmd_replies(ctx, a, cursor=None):
    pid = parse_post(a.target)
    args = {"id": pid, "sort": a.sort, "n": a.n, **({"others": True} if a.others else {})}

    def page(c):
        d = ctx.fx.conversation(pid, a.sort, c)
        return d.get("replies") or [], (d.get("cursor") or {}).get("bottom"), d.get("thread") or []
    recs, nxt, err = fetch_list(ctx, a, "replies", args, page, a.n, max_pages=3, cursor=cursor, page_size=40)
    if a.others:  # drop the root author's own thread continuation
        root = ctx.store.post(pid)[0] or ctx.fetch_post(pid)
        recs = [r for r in recs if (r["handle"] or "").lower() != (root["handle"] or "").lower()]
    return list_out(ctx, "replies", args, recs, nxt, err, a.n)


def cmd_quotes(ctx, a, cursor=None):
    pid = parse_post(a.target)
    args = {"id": pid, "n": a.n}
    page = results_page(lambda c: ctx.fx.quotes(pid, min(a.n, FX_MAX_COUNT), c))
    recs, nxt, err = fetch_list(ctx, a, "quotes", args, page, a.n, max_pages=fx_pages(a.n), cursor=cursor)
    return list_out(ctx, "quotes", args, recs, nxt, err, a.n)


def cmd_posts(ctx, a, cursor=None):
    h = parse_user(a.target).lower()
    args = {"h": h, "n": a.n, "replies": bool(a.replies), **({"original": True} if a.original else {})}
    count, pages = min(FX_MAX_COUNT, a.n * 3 if a.original else a.n), []
    # --original: drop reposts and replies on the raw posts, keep paging until n are left or 3 pages were read
    keep = (lambda p: not p.get("reposted_by") and not p.get("replying_to")) if a.original else None
    page = results_page(lambda c: ctx.fx.statuses(h, count, c, a.replies), pages)
    max_pages = 3 if a.original else fx_pages(a.n)
    recs, nxt, err = fetch_list(ctx, a, "posts", args, page, a.n, max_pages=max_pages, cursor=cursor, keep=keep)
    o = list_out(ctx, "posts", args, recs, nxt, err, a.n)
    if a.original:
        o.extra = f"pages={len(pages) or 'cache'}"
    return o


def cmd_search(ctx, a, cursor=None):
    q = a.query.strip()
    if not q:
        raise UsageError("empty search query")
    br = ctx.session if ctx.session and not cursor and not getattr(a, "no_breaker", False) else None
    if br:
        until = br.breaker()[1]
        if until > time.time():  # open: skip fx (a --fresh does not bypass it) and go straight to the session
            return session_search(ctx, a, q, XqError("breaker_open", "fx", f"fx search is skipped until {hhmm(until)} after repeated failures"))
    try:
        o = fx_search(ctx, a, q, cursor)
        if br and "fx" in ctx.srcs:  # a cache hit says nothing about fx
            br.breaker_note(True)
        return o
    except XqError as e:
        if cursor or not ctx.session or e.kind not in SESSION_FALLBACK:  # a cursor cannot be continued in a browser
            raise
        if br:
            br.breaker_note(False)
        return session_search(ctx, a, q, e)


def hhmm(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%H:%MZ")


def session_search(ctx, a, q, fx_err):
    """Ask the configured logged-in session and return the same list shape."""
    want = a.n if not (a.all or a.top) else 100 if a.all else max(40, a.n * 2)
    tried = f"fx:{fx_err.kind}"
    try:
        recs, _, _ = fetch_list(ctx, a, "search", {"q": q, "n": want, "via": "session"},
                                lambda c: (ctx.session.search(q, want), None, []), want, src="session")
    except XqError as e:
        fx_err.tried, fx_err.hint = f"{tried},session:{e.kind}", f"fx search is down and the session fallback did not answer ({e.detail})"
        raise fx_err
    if a.top:
        recs = sorted(recs, key=lambda r: r["likes"] or 0, reverse=True)
    o = list_out(ctx, "search", {}, recs, None, None, 10**6 if a.all else a.n)
    o.extra = f"tried={tried},session:ok" + (" top=session" if a.top else "")
    why = fx_err.detail if fx_err.kind == "breaker_open" else f"fx search failed ({fx_err.kind})"
    o.hint = f"{why}; posts come from the logged-in session, some counts can be missing"
    return o


def fx_search(ctx, a, q, cursor):
    pages = []

    def pager(query, count):
        return results_page(lambda c: ctx.fx.search(query, count, c), pages)
    if a.all:  # follow cursors until a page comes back short or empty (or --max-pages), one footer
        args = {"q": q, "all": a.max_pages}
        recs, _, err = fetch_list(ctx, a, "search", args, pager(q, 100), 10**6, max_pages=a.max_pages, page_size=100)
        o = list_out(ctx, "search", args, recs, None, err, 10**6)
        o.extra = f"pages={len(pages) or 'cache'}"
        return o
    if not a.top:
        args = {"q": q, "n": a.n}
        recs, nxt, err = fetch_list(ctx, a, "search", args, pager(q, min(a.n, FX_MAX_COUNT)), a.n,
                                    max_pages=fx_pages(a.n), cursor=cursor)
        return list_out(ctx, "search", args, recs, nxt, err, a.n)
    # --top: the upstream ignores feed=top, so raise min_faves until enough hits come back
    # (<= 3 single-page probes), then take up to 3 pages at the last threshold; sort by likes.
    steps = [None] if "min_faves:" in q else list(TOP_STEPS)
    pool, used, err = {}, "none", None
    for i, thr in enumerate(steps):
        qq = q if thr is None else f"{q} min_faves:{thr}"
        count = min(100, max(40, a.n * 2))
        recs, _, err = fetch_list(ctx, a, "search", {"q": qq, "n": count}, pager(qq, count), count,
                                  max_pages=3 if i == len(steps) - 1 else 1)
        pool = {r["id"]: r for r in recs}
        used = "min_faves:" + str(thr) if thr else "query"
        if len(pool) >= a.n or err:
            break
    ranked = sorted(pool.values(), key=lambda r: r["likes"] or 0, reverse=True)
    o = list_out(ctx, "search", {}, ranked, None, err, a.n)
    o.extra = f"top={used}"
    return o


def cmd_more(ctx, a):
    if not a.handle:
        raise UsageError("pass the cursor handle printed as more=@cXXXXXX in the previous footer, e.g. xq more @c1a2b3c")
    verb, args, cursor = ctx.store.cursor(a.handle)
    sub = argparse.Namespace(fresh=a.fresh, n=args.get("n", 20), sort=args.get("sort"), top=False, all=False,
                             replies=args.get("replies", False), original=args.get("original", False),
                             others=args.get("others", False), target=args.get("id") or args.get("h"), query=args.get("q"))
    try:
        out = {"replies": cmd_replies, "quotes": cmd_quotes, "posts": cmd_posts, "search": cmd_search}[verb](ctx, sub, cursor)
    except XqError as e:
        if verb == "replies":
            e.hint = CONVERSATION_HINT
        raise
    out.cmd = "more"
    if not out.items and out.status == "ok":
        out.extra, out.empty_hint = "end", "end of results"
    return out


def cmd_user(ctx, a):
    h = parse_user(a.target)
    u, ts = (None, None) if a.fresh else ctx.store.user(h)
    if u and ctx.now() - ts < TTL["user"]:
        ctx.hit(ts)
    else:
        u = norm_user(ctx.fx.profile(h).get("user") or {}, ctx.now())
        if not u["handle"]:
            raise XqError("parse", "fx", "no user in response")
        ctx.store.save_user(u)
        ctx.srcs.add("fx")
    return Out("user", [u], "user", lines=[fmt_user(u, a.exact)])


def cmd_article(ctx, a):
    pid = parse_post(a.target)
    raw = None if a.fresh else ctx.store.raw(pid)
    if raw and article_blocks(raw.get("article")):
        ctx.hit(ctx.store.post(pid)[1])
    else:
        d = ctx.fx.status(pid)  # syndication carries no article body, so fx only
        raw = d.get("status") or d.get("tweet") or {}
        ctx.save([raw])
    art = raw.get("article")
    if not article_blocks(art):
        return Out("article", status="not_found", nf_id=pid, reason="no_article")
    md = article_markdown(art)
    item = {"id": pid, "title": clean(art.get("title") or ""), "words": article_words(art), "text": md}
    body = "\n".join("  " + ln if ln else ln for ln in md.split("\n"))  # no content line may start with '#'
    return Out("article", [item], "text", lines=[body], extra=f"words={item['words']}")


def media_dir(pid):
    return os.path.join(os.environ.get("XQ_HOME") or os.path.expanduser("~/.local/share/xq"), "media", pid)


def cmd_media(ctx, a):
    """Download a post's images and best mp4 into the media cache; --to copies them into a directory."""
    pid = parse_post(a.target)
    r, count, files = fresh_post(ctx, a, pid), {}, []
    for m in r["media"]:
        kind = {"photo": "img", "video": "vid", "gif": "gif"}.get(m["type"])
        url = m["url"] if kind == "img" else m["best_mp4"] or m["url"]
        if not kind or not url:
            continue
        count[kind] = count.get(kind, 0) + 1
        ext = (os.path.splitext(urllib.parse.urlparse(url).path)[1] or ".jpg") if kind == "img" else ".mp4"
        dest = os.path.join(media_dir(pid), f"{kind}{count[kind]}{ext}")
        if not (os.path.exists(dest) and os.path.getsize(dest)):
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            ctx.media.download(url, dest)
        if a.to:
            os.makedirs(a.to, exist_ok=True)
            dest = shutil.copy2(dest, os.path.join(a.to, os.path.basename(dest)))
        files.append({"path": dest, "kind": kind, "bytes": os.path.getsize(dest), "url": url})
    o = Out("media", files, "text", lines=[f"{f['path']} {f['kind']} {f['bytes']}B" for f in files])
    o.empty_hint = "this post has no images or video"
    return o


def corpus_row(r, topic):
    """One row in the schema of tools/x-scraper/data/corpus-*.jsonl, so x_curate.py and x_report.py can read it."""
    return {"author_handle": "@" + (r["handle"] or ""), "author_name": r["name"],
            "counts": {"bookmark": r["bookmarks"], "like": r["likes"], "reply": r["replies"], "repost": r["reposts"]},
            "has_media": bool(r["media"]), "id": r["id"], "is_pinned": False, "is_promoted": False,
            "is_reply": bool(r["reply_to_handle"]), "lang": r["lang"], "media": [m["url"] for m in r["media"] if m.get("url")],
            "permalink": r["url"], "posted_at": (r["created_at"] or "").replace("Z", ".000Z"),
            "quotelinks": int(bool(r["quote_id"])),
            "social_context": f"@{r['reposted_by']} reposted" if r["reposted_by"] else None,
            "text": r["text"], "text_chars": len(r["text"]),
            "thread_link": bool(r["reply_to_handle"]) and r["reply_to_handle"].lower() == (r["handle"] or "").lower(),
            "views": "" if r["views"] is None else fmt_n(r["views"], floor=1000).upper(), "topic": topic}


def cmd_export(ctx, a):
    t = a.target.strip()
    base = dict(fresh=a.fresh, n=a.n, sort="likes", top=False, all=False, replies=False, original=False, others=False,
                max_pages=a.max_pages, handle=None)
    if re.fullmatch(r"@c[0-9a-f]{6}", t):  # a cursor handle: export that listing page
        o = cmd_more(ctx, argparse.Namespace(**{**base, "handle": t}))
    elif t.startswith("@") or re.match(r"^https?://", t):
        o = cmd_posts(ctx, argparse.Namespace(**{**base, "target": t, "n": min(a.n, 100)}))
    else:
        o = cmd_search(ctx, argparse.Namespace(**{**base, "query": t, "all": True}))
    rows = [corpus_row(r, t) for r in o.items]
    o.cmd, o.mode, o.items, o.n, o.more = "export", "text", rows, len(rows), None
    o.lines = [json.dumps(r, ensure_ascii=False) for r in rows]
    return o


def cmd_find(ctx, a):
    recs = ctx.store.find(a.query, a.n)
    ctx.srcs.add("cache")
    ctx.ages.append(0)
    o = Out("find", recs)
    o.empty_hint = "nothing in the local store matches; use `xq search` to query X"
    return o


def cmd_show(ctx, a):
    pid = parse_post(a.target)
    r, ts = ctx.store.post(pid)
    if not r:
        return Out("show", status="not_found", nf_id=pid, reason="not_cached")
    ctx.hit(ts)
    lines = [f"{k}: {json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v}".replace("\n", "↵")
             for k, v in r.items() if k != "text"]
    lines.insert(5, "text:\n  " + (r["text"] or "").replace("\n", "\n  "))
    return Out("show", [r], "text", lines=lines)


def cmd_raw(ctx, a):
    pid = parse_post(a.target)
    vers = ctx.store.versions(pid)
    if not vers:
        return Out("raw", status="not_found", nf_id=pid, reason="not_cached")
    ctx.hit(ctx.store.post(pid)[1])
    items = [{"id": pid, "version": i + 1, "src": v[0], "fetched_at": v[1], "sha1": v[2], "bytes": v[4]} for i, v in enumerate(vers)]
    if a.all:
        return Out("raw", items, "text", lines=[f"v{i['version']} src={i['src']} fetched_at={i['fetched_at']} "
                                                 f"sha1={i['sha1'][:12]} bytes={i['bytes']}" for i in items])
    src, at, sha, obj, _ = vers[-1]
    head = f"src={src} fetched_at={at} sha1={sha[:12]} version={len(vers)}/{len(vers)}"
    return Out("raw", [{**items[-1], "raw": obj}], "text", lines=[head, json.dumps(obj, ensure_ascii=False, separators=(",", ":"))])


CANARY = (  # the fixed read set of `xq doctor --deep`: name, argv (a long post, an Article, a thread, a search, a profile)
    ("long_post", ["get", "2103101321209597981"]),
    ("article", ["article", "2101982527871131955"]),
    ("thread", ["thread", "2105734199286345742"]),
    ("search", ["search", "from:ClaudeDevs", "-n", "5", "--no-breaker"]),
    ("user", ["user", "ClaudeDevs"]),
)
CANARY_STALE = 12 * 3600  # a deep check older than 12 hours is stale


def canary_path():
    return os.path.join(xq_home(), "canary.json")


def run_canary(ctx):
    """Read the fixed set with --fresh and return a canary document.

    The browser fallback is disabled so the check measures upstream health
    without using a logged-in account.
    """
    checks, session, ctx.session = [], ctx.session, None
    for name, argv in CANARY:
        a = build_parser().parse_args([argv[0], "--fresh", *argv[1:]])
        t, err = time.monotonic(), None
        ctx.srcs, ctx.ages = set(), []  # so each check records the backend that answered it
        try:
            o = HANDLERS[a.cmd](ctx, a)
            if o.status != "ok" or not o.n:
                err = f"{o.status} {o.reason or 'empty'}"
            elif a.cmd == "get" and any(r.get("truncated") for r in o.items):
                err = "truncated: fx failed and syndication answered"
        except XqError as e:
            err = f"{e.kind} {e.detail}"
        except Exception as e:  # a canary must record a crash, not die on it
            err = f"{type(e).__name__} {e}"
        checks.append({"name": name, "cmd": argv[0], "ok": err is None, "ms": int((time.monotonic() - t) * 1000),
                       "src": ctx.src(), "error": clean(err)[:160] if err else None})
    ctx.session = session
    return {"version": 1, "time": iso(ctx.now()), "epoch": int(ctx.now()),
            "ok": all(c["ok"] for c in checks), "checks": checks}


def write_canary(doc, path=None):
    path = path or canary_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)


def read_canary(path=None):
    try:
        with open(path or canary_path(), encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) and isinstance(doc.get("checks"), list) else None
    except (OSError, ValueError):
        return None


def canary_line(doc, now):
    """One line for `xq doctor`: last canary result and its age."""
    if not doc:
        return "canary: none yet (`xq doctor --deep` runs the checks and writes canary.json)"
    age = max(0, now - doc.get("epoch", 0))
    bad = [c for c in doc["checks"] if not c.get("ok")]
    ok = len(doc["checks"]) - len(bad)
    line = f"canary: {ok}/{len(doc['checks'])} ok age={fmt_age(age)} at={doc.get('time')}"
    if bad:
        line += " failing=" + ",".join(f"{c['name']}({c.get('error')})" for c in bad)
    return line + (" STALE" if age > CANARY_STALE else "")


def cmd_doctor_deep(ctx, a):
    doc = run_canary(ctx)
    write_canary(doc)
    bad = [c["name"] for c in doc["checks"] if not c["ok"]]
    lines = ["check      status  ms    src      error"] + [
        f"{c['name']:<10} {'ok' if c['ok'] else 'fail':<7} {c['ms']:<5} {c.get('src', '-'):<8} {c['error'] or ''}" for c in doc["checks"]]
    o = Out("doctor", doc["checks"], "text", lines=lines)
    o.n = len(doc["checks"]) - len(bad)
    if bad:
        o.status = "partial" if o.n else "failed"
        o.asked, o.reason, o.tried = len(doc["checks"]), "canary:" + ",".join(bad), ",".join(bad)
        o.hint = "see the error column; the result is in canary.json"
    o.extra = f"deep canary={canary_path()}"
    return o


def cmd_doctor(ctx, a):
    if getattr(a, "deep", False):
        return cmd_doctor_deep(ctx, a)
    rows, ok = [], 0
    for name, call, note in (("fx", lambda: ctx.fx.status(KNOWN_POST)["status"], "api.fxtwitter.com/2 status"),
                             ("syn", lambda: ctx.syn.tweet(KNOWN_POST), "cdn.syndication.twimg.com tweet-result")):
        t = time.monotonic()
        try:
            p = call()
            likes = p.get("likes", p.get("favorite_count"))
            rows.append({"check": name, "status": "ok", "ms": int((time.monotonic() - t) * 1000), "note": f"{note} likes={likes}"})
            ok += 1
            ctx.srcs.add(name)
        except XqError as e:
            rows.append({"check": name, "status": "fail", "ms": int((time.monotonic() - t) * 1000), "note": f"{note} {e.kind} {e.detail}"[:100]})
    s = ctx.store.stats()
    rows.append({"check": "store", "status": "ok", "ms": 0, "note": f"{s['path']} posts={s['posts']} users={s['users']} listings={s['listings']} "
                                                                    f"cursors={s['cursors']} search={s['fts']} size={s['bytes'] // 1024}KB"})
    if ctx.session:
        st = ctx.session.state()
        cool = f"cooldown until {iso(st['cooldown_until'])} ({st['reason']})" if st["cooldown_until"] else "no cooldown"
        rows.append({"check": "session", "status": "ok" if st["connected"] and not st["cooldown_until"] else "down", "ms": 0,
                     "note": f"agent-browser {'connected' if st['connected'] else 'NOT connected'}; {cool}; today {st['today']}/{st['cap']}"})
        fails, until = ctx.session.breaker()
        is_open = until > time.time()
        rows.append({"check": "breaker", "status": "open" if is_open else "ok", "ms": 0, "note": "fx search breaker: " + (
            f"open until {hhmm(until)} ({fails} failures in a row)" if is_open else
            f"closed ({fails} failure(s) in a row)" if fails else "closed")})
    lines = ["check   status  ms    note"] + [f"{r['check']:<7} {r['status']:<7} {r['ms']:<5} {r['note']}" for r in rows]
    lines += ["", canary_line(read_canary(), ctx.now())]
    lines += ["", "verb       backend  fallback  limits",
              "get        fx       syn       syn truncates posts >280 chars, no article body, no views/reposts",
              "thread     fx       -         author chain only",
              "replies    fx       -         40 per page, up to 3 pages per call",
              "quotes     fx       -         -n per page",
              "search     fx       session   latest only; optional logged-in browser fallback via agent-browser (--browser-fallback)",
              "user,posts fx       -         posts include reposts (rt:@x)",
              "article    fx       -         fx only; syndication has no article body",
              "find,show,raw  local store  -   no network"]
    o = Out("doctor", rows, "text", lines=lines)
    o.status = "ok" if ok == 2 else ("partial" if ok else "failed")
    if ok < 2:
        o.asked, o.reason, o.hint = 2, "backend_down", "see the check table; retry later or run `xq get <id>` to try the fallback"
        o.tried = ",".join(f"{r['check']}:{r['status']}" for r in rows[:2])
    o.n = ok
    return o


HANDLERS = {"get": cmd_get, "thread": cmd_thread, "replies": cmd_replies, "quotes": cmd_quotes, "search": cmd_search,
            "user": cmd_user, "posts": cmd_posts, "article": cmd_article, "more": cmd_more, "find": cmd_find,
            "show": cmd_show, "raw": cmd_raw, "doctor": cmd_doctor, "media": cmd_media, "export": cmd_export}


# ----------------------------------------------------------------------- cli

class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError(message)


def build_parser():
    common = Parser(add_help=False)
    common.add_argument("--json", action="store_true", help="one JSON object instead of text")
    common.add_argument("--fresh", action="store_true", help="bypass the cache")
    common.add_argument("--chars", type=int, default=None, help="cut list text at N chars (0 = never)")
    common.add_argument("--stats", action="store_true", help="add upstream bytes/requests to the footer")
    common.add_argument("--exact", action="store_true", help="print counts as full integers (default: exact below 10,000)")
    common.add_argument("--plain", action="store_true", help="always print the one-line agent format, even on a terminal")
    p = Parser(prog="xq", description="token-efficient X/Twitter reader")
    sub = p.add_subparsers(dest="cmd", required=True, parser_class=Parser)

    def verb(name, helptext, *positional, n=None, extra=()):
        v = sub.add_parser(name, parents=[common], help=helptext)
        for pos in positional:
            v.add_argument(pos[0], **pos[1])
        if n:
            v.add_argument("-n", type=int, default=n, help=f"how many (default {n})")
        for flag, kw in extra:
            v.add_argument(flag, **kw)
        return v
    target = ("target", {"help": "post id or URL"})
    verb("get", "one line per post, full text", ("targets", {"nargs": "+", "help": "post ids or URLs"}))
    verb("thread", "the author's thread", target)
    verb("replies", "replies to a post", target, n=40, extra=[("--sort", {"choices": ["likes", "recent"], "default": "likes"}),
                                                                        ("--others", {"action": "store_true", "help": "drop the root author's own replies"})])
    verb("quotes", "quote posts of a post", target, n=20)
    verb("search", "search X (latest; --top = best by likes)", ("query", {"help": "X search query"}), n=20,
         extra=[("--top", {"action": "store_true", "help": "add min_faves thresholds, up to 3 pages, sort by likes"}),
                ("--all", {"action": "store_true", "help": "follow cursors until a page is short or empty"}),
                ("--max-pages", {"type": int, "default": 5, "help": "page cap for --all (default 5)"}),
                ("--browser-fallback", {"action": "store_true", "help": "allow the logged-in browser fallback for this search"}),
                ("--no-breaker", {"action": "store_true", "help": "ignore the fx search circuit breaker (canary, tests)"})])
    verb("user", "profile", ("target", {"help": "@handle or profile URL"}))
    verb("posts", "a user's recent posts", ("target", {"help": "@handle"}), n=20,
         extra=[("--replies", {"action": "store_true", "help": "include replies"}),
                ("--original", {"action": "store_true", "help": "drop reposts and replies, keep quotes (<= 3 pages)"})])
    verb("article", "full article text", target)
    verb("more", "next page of an earlier listing", ("handle", {"nargs": "?", "help": "@cN from a footer (default: latest)"}))
    verb("find", "search the local store only", ("query", {}), n=20)
    verb("show", "full stored record", target)
    verb("raw", "stored upstream JSON (latest version; --all lists versions)", target,
         extra=[("--all", {"action": "store_true", "help": "list every stored version"})])
    verb("doctor", "check backends and the store; shows the last canary", extra=[("--deep", {"action": "store_true", "help": "run the canary read set now and write canary.json (uses canary.db)"})])
    verb("media", "download a post's images and video into the media cache", target,
         extra=[("--to", {"metavar": "DIR", "help": "also copy the files into DIR and print those paths"})])
    verb("export", "JSONL corpus rows for @handle, a search query or an @cXXXXXX listing", ("target", {"help": "@handle, query or cursor handle"}), n=100,
         extra=[("--as", {"choices": ["corpus"], "default": "corpus"}), ("--max-pages", {"type": int, "default": 5})])
    return p


def make_footer(o, ctx, ms, stats):
    tail = [f"cmd={o.cmd}", f"ms={ms}"]
    if o.status == "ok":
        f = ["ok", *tail[:1], f"n={o.n}", f"src={ctx.src()}", f"cache={ctx.cache()}", tail[1]]
        f += [f"more={o.more}"] * bool(o.more) + [o.extra] * bool(o.extra)
    else:
        head = {"partial": [f"n={o.n}/{o.asked}", f"reason={o.reason}"],
                "failed": [f"reason={o.reason}", f"tried={o.tried or '-'}"],
                "not_found": [f"id={o.nf_id}", f"reason={o.reason}"]}[o.status]
        f = [o.status, *head] + [f"retry={o.retry}"] * bool(o.retry) + tail + [f"more={o.more}"] * bool(o.more)
    if stats and ctx:
        f.append(f"up={ctx.fx.bytes_in + ctx.syn.bytes_in}B req={ctx.fx.requests + ctx.syn.requests}")
    if o.hint and o.status in ("partial", "failed"):
        f.append(f"hint={o.hint}")
    return "# " + " ".join(f)


def usage_footer(e):
    return "# failed reason=usage hint=" + str(e).replace("\n", " ")


def hint_for(e):
    return e.hint or {"rate_limited": f"upstream rate limit; wait {e.retry_after or 30}s then retry",
            "bad_request": "upstream rejected the request; check the id, handle or query syntax",
            "parse": "upstream returned unexpected data; try `xq doctor`",
            "upstream_404_unconfirmed": "fx answered 404 three times but its account pool is flaky, so this is NOT proof the object is gone; retry in a minute"
            }.get(e.kind, "upstream unreachable or erroring; retry in a minute or run `xq doctor`")


def error_out(cmd, e, target=None):
    o = Out(cmd)
    if e.kind in ("not_found", "protected"):
        o.status, o.nf_id, o.reason = "not_found", target or "?", e.reason
        return o
    o.status, o.reason, o.tried, o.retry = "failed", e.kind, e.tried or f"{e.backend}:{e.code or e.kind}", e.retry_after
    o.hint = hint_for(e)
    return o


def card_of(raw):
    """The link card FxTwitter attaches to a post (destination, title, description), from its stored upstream JSON."""
    card = (raw or {}).get("card")
    if not isinstance(card, dict) or not (card.get("title") or card.get("description") or card.get("url")):
        return None
    return {k: clean(card[k]) if isinstance(card.get(k), str) else None for k in ("url", "title", "description", "domain")}


def json_item(r, ctx):
    """A post record for --json output, plus what the one-line format shows under the line: the quoted post and the
    link card. Both come from the store (the quoted post is saved with its parent), so no extra upstream call."""
    if not (isinstance(r, dict) and "quote_id" in r and "media" in r):
        return r
    out = dict(r)
    card = card_of(ctx.store.raw(r["id"]))
    if card:
        out["card"] = card
    q = ctx.lookup(r["quote_id"]) if r["quote_id"] else None
    if q:
        out["quote"] = {k: q[k] for k in ("id", "handle", "name", "text", "created_at", "is_long", "media")}
    return out


def render(o, a, ctx, footer):
    if a.json:
        items = [json_item(r, ctx) for r in o.items] if o.cmd in ("get", "thread", "replies", "quotes", "posts", "search") else o.items
        body = {"status": o.status, "cmd": o.cmd, "n": o.n, "src": ctx.src(), "items": items, "more": o.more, "footer": footer}
        body.update({k: v for k, v in (("reason", o.reason), ("tried", o.tried), ("hint", o.hint)) if v})
        return json.dumps(body, ensure_ascii=False)
    chars = a.chars if a.chars is not None else 0 if o.cmd == "thread" else 280
    lines = []
    if o.mode == "list":
        lines = [fmt_line(r, chars, a.exact) for r in o.items]
    elif o.mode == "get":
        for r in o.items:
            lines += [fmt_line(r, a.chars or 0, a.exact), *get_sublines(r, ctx.lookup)]
    else:
        lines = o.lines
    if o.status == "ok" and (o.hint or (not o.items and o.empty_hint)):
        lines.append("hint: " + (o.hint or o.empty_hint))
    return "\n".join([*lines, footer])


HUMAN_CMDS = {"get", "thread", "replies", "quotes", "search", "posts", "user", "more"}


def human_view(o, a, ctx, footer, out):
    """Print the rich view and return True, but only for a person: a TTY, no --json or --plain, and rich importable.
    The view is built off-screen first, so a drawing bug falls back to the plain format instead of half an output."""
    if a.json or a.plain or o.cmd not in HUMAN_CMDS or not getattr(out, "isatty", lambda: False)():
        return False
    try:
        import xq_tui
        console = xq_tui.make_console(out)
        chars = (a.chars or 0) if o.mode == "get" else 280 if a.chars is None else a.chars
        with console.capture() as cap:
            xq_tui.render(o, ctx.lookup, footer, console, chars, a.exact)
    except Exception:  # ImportError when rich is absent; anything else is a bug the agent format must not inherit
        return False
    print(cap.get(), end="", file=out)
    return True


def main(argv=None, ctx=None, out=None):
    t0 = time.monotonic()
    out = out or sys.stdout
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--selftest"]:
        import unittest
        here = os.path.dirname(os.path.abspath(__file__))
        sys.path[:0] = [here, os.path.join(here, "tests")]
        res = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromName("test_xq"))
        return 0 if res.wasSuccessful() else 1
    if argv[:1] == ["--argv0"]:
        argv = [x for x in sys.stdin.buffer.read().decode("utf-8").split("\0") if x != ""]
        while argv and re.match(r"^XQ_[A-Z_]+=", argv[0]):  # accept forwarded XQ_* settings as leading arguments
            k, _, v = argv.pop(0).partition("=")
            os.environ[k] = v
    ms = lambda: int((time.monotonic() - t0) * 1000)
    try:
        a = build_parser().parse_args(argv)
    except UsageError as e:
        print(usage_footer(e), file=out)
        return EXIT["usage"]
    if ctx is None:
        home = os.environ.get("XQ_HOME") or os.path.expanduser("~/.local/share/xq")
        db = os.environ.get("XQ_DB") or os.path.join(home, "canary.db" if getattr(a, "deep", False) else "xq.db")  # the canary never writes the agents' store
        store = Store(os.path.expanduser(db))
        fallback = getattr(a, "browser_fallback", False) or os.environ.get("XQ_SESSION_FALLBACK", "").lower() in ("1", "true", "yes", "on")
        session = SessionClient(os.path.join(os.path.expanduser(home), "session.db")) if fallback else None
        ctx = Ctx(store, FxClient(store), SyndicationClient(store), media=MediaClient(store), session=session)
    target = getattr(a, "target", None) or getattr(a, "handle", None) or ",".join(getattr(a, "targets", None) or [])
    try:
        o = HANDLERS[a.cmd](ctx, a)
    except UsageError as e:
        print(usage_footer(e), file=out)
        return EXIT["usage"]
    except XqError as e:
        o = error_out(a.cmd, e, target)
    footer = make_footer(o, ctx, ms(), a.stats)
    if not human_view(o, a, ctx, footer, out):
        print(render(o, a, ctx, footer), file=out)
    return EXIT[o.status]


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
