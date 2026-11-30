"""Offline tests for xq: parsing, normalization, formats, cache, CLI and errors.

Run: python3 test_xq.py   (no network, ever)
"""
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.dirname(HERE)]
import xq  # noqa: E402

T0 = 1_791_400_000.0
THEO, LONG, ART = "2107615261893464226", "2103101321209597981", "2101982527871131955"


def fx(name):
    with open(os.path.join(HERE, "fixtures", name + ".json"), encoding="utf-8") as f:
        return json.load(f)


class Clock:
    def __init__(self):
        self.t = T0

    def __call__(self):
        return self.t


class Fake:
    """Stand-in for FxClient / SyndicationClient: one handler per method name."""
    bytes_in = requests = 0

    def __init__(self, **handlers):
        self.h, self.calls = handlers, []

    def __getattr__(self, name):
        def call(*args):
            self.calls.append((name, *args))
            h = self.h[name]
            return h(*args) if callable(h) else h
        return call


def boom(kind, backend="fx", code=None, detail=""):
    def raiser(*_):
        raise xq.XqError(kind, backend, detail, code)
    return raiser


STORES = []


def new_store(clock):
    STORES.append(xq.Store(":memory:", now=clock))
    return STORES[-1]


_NET = mock.patch.object(socket.socket, "connect", side_effect=OSError("tests are offline"))


def setUpModule():
    _NET.start()  # any test that reaches for the network fails loudly


def tearDownModule():
    _NET.stop()
    for s in STORES:
        s.db.close()


def run(argv, fxc=None, syn=None, store=None, clock=None, media=None, session=None):
    clock = clock or Clock()
    ctx = xq.Ctx(store or new_store(clock), fxc or Fake(), syn or Fake(), now=clock, media=media, session=session)
    buf = io.StringIO()
    code = xq.main(argv, ctx, buf)
    return code, buf.getvalue(), ctx


class PackagingAndConfiguration(unittest.TestCase):
    def test_source_launcher_finds_the_sibling_engine_from_another_directory(self):
        with tempfile.TemporaryDirectory() as cwd:
            env = dict(os.environ, HOME=cwd)
            env.pop("XQ_ENGINE", None)
            p = subprocess.run(["bash", os.path.join(HERE, "xq"), "--help"], cwd=cwd, env=env,
                               capture_output=True, text=True, timeout=10)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("token-efficient X/Twitter reader", p.stdout)

    def test_browser_fallback_is_disabled_by_default(self):
        store = xq.Store(":memory:")
        self.addCleanup(store.db.close)
        with mock.patch.object(xq, "Store", return_value=store), \
                mock.patch.object(xq, "SessionClient") as session, \
                mock.patch.dict(os.environ, {}, clear=True):
            code = xq.main(["find", "query"], out=io.StringIO())
        self.assertEqual(code, 0)
        session.assert_not_called()

    def test_browser_fallback_can_be_enabled_per_command(self):
        store = xq.Store(":memory:")
        self.addCleanup(store.db.close)
        quiet = {"search": lambda ctx, a: xq.Out("search", mode="list")}
        with mock.patch.object(xq, "Store", return_value=store), \
                mock.patch.object(xq, "SessionClient") as session, \
                mock.patch.dict(xq.HANDLERS, quiet), \
                mock.patch.dict(os.environ, {}, clear=True):
            code = xq.main(["search", "query", "--browser-fallback"], out=io.StringIO())
        self.assertEqual(code, 0)
        session.assert_called_once()

    def test_browser_fallback_can_be_enabled_by_environment(self):
        store = xq.Store(":memory:")
        self.addCleanup(store.db.close)
        quiet = {"search": lambda ctx, a: xq.Out("search", mode="list")}
        with mock.patch.object(xq, "Store", return_value=store), \
                mock.patch.object(xq, "SessionClient") as session, \
                mock.patch.dict(xq.HANDLERS, quiet), \
                mock.patch.dict(os.environ, {"XQ_SESSION_FALLBACK": "1"}, clear=True):
            code = xq.main(["search", "query"], out=io.StringIO())
        self.assertEqual(code, 0)
        session.assert_called_once()


class Parsing(unittest.TestCase):
    def test_post_targets(self):
        for s in (THEO, f"https://x.com/theo/status/{THEO}", f"https://twitter.com/theo/status/{THEO}?s=20&t=abc",
                  f"https://mobile.twitter.com/theo/status/{THEO}", f"https://fxtwitter.com/theo/status/{THEO}/video/1",
                  f"https://vxtwitter.com/i/status/{THEO}", f"x.com/theo/status/{THEO}"):
            self.assertEqual(xq.parse_target(s), ("post", THEO), s)

    def test_user_targets(self):
        for s in ("@theo", "https://x.com/theo", "https://twitter.com/theo?lang=en"):
            self.assertEqual(xq.parse_target(s), ("user", "theo"), s)
        self.assertEqual(xq.parse_user("theo"), "theo")

    def test_rejects_garbage(self):
        for s in ("not-a-url", "", "https://example.com/theo/status/1", "https://x.com/i/article/123"):
            with self.assertRaises(xq.UsageError, msg=s):
                xq.parse_target(s)
        with self.assertRaises(xq.UsageError):
            xq.parse_post("@theo")


class SyndicationToken(unittest.TestCase):
    def test_matches_node(self):
        # Reference values use ((Number(id)/1e15)*Math.PI).toString(36), minus '0' and '.'
        for pid, token in ((THEO, "53x9o4w398s"), (LONG, "53j35lvx89i"), (ART, "53fkmfph4zm"),
                           ("1", "bhi2ay3f28n"), ("123456789012345678", "arumtis9w99"), ("2105734199286345742", "53rcxdqt1m")):
            self.assertEqual(xq.syn_token(pid), token, pid)


class Formats(unittest.TestCase):
    def test_compact_numbers(self):
        got = [xq.fmt_n(n) for n in (None, 0, 999, 1000, 1234, 9999, 12345, 150000, 999950, 4_400_000)]
        self.assertEqual(got, ["-", "0", "999", "1000", "1234", "9999", "12.3k", "150k", "1M", "4.4M"])
        self.assertEqual([xq.fmt_n(n, exact=True) for n in (12345, 4_400_000)], ["12345", "4400000"])
        self.assertEqual(xq.fmt_n(1234, floor=1000), "1.2k")

    def test_age(self):
        self.assertEqual([xq.fmt_age(s) for s in (5, 180, 7200, 200000)], ["5s", "3m", "2h", "2d"])

    def test_text_cut_and_newlines(self):
        self.assertEqual(xq.fmt_text("a\nb\r\nc", 0), "a↵b↵c")
        self.assertEqual(xq.fmt_text("x" * 300, 280), "x" * 280 + "…[+20]")

    def test_line_shape(self):
        r = xq.norm_fx(fx("fx_status_theo")["status"], T0)
        line = xq.fmt_line(r)
        self.assertRegex(line, r"^\d+ @theo 2026-10-06 23:33 L2732 R44 C143 V150k \+vid q:2107269392874782873 \| Holy shit")
        self.assertNotIn("\n", line)


class Normalization(unittest.TestCase):
    def test_video_and_quote(self):
        r = xq.norm_fx(fx("fx_status_theo")["status"], T0)
        self.assertEqual((r["id"], r["handle"], r["created_at"]), (THEO, "theo", "2026-10-06T23:33:30Z"))
        self.assertEqual(r["quote_id"], "2107269392874782873")
        vid = r["media"][0]
        self.assertEqual((vid["type"], vid["width"], vid["height"]), ("video", 2278, 1762))
        self.assertIn("2278x1762", vid["best_mp4"])
        self.assertFalse(r["truncated"])
        self.assertIn("🤯", r["text"])  # fx `text` is clean; `raw_text.text` is mojibake

    def test_long_post(self):
        r = xq.norm_fx(fx("fx_status_long")["status"], T0)
        self.assertTrue(r["is_long"])
        self.assertGreater(len(r["text"]), 280)
        self.assertIn("+long", xq.flags(r))

    def test_article(self):
        r = xq.norm_fx(fx("fx_status_article")["status"], T0)
        self.assertEqual(r["article"]["words"], 2269)
        self.assertIn("+art", xq.flags(r))
        md = xq.article_markdown(fx("fx_status_article")["status"]["article"])
        self.assertTrue(md.startswith("# How to Build an AI Market Analyst"))
        self.assertIn("## Layer 1: data first, LLM second", md)

    def test_syndication_long_is_truncated(self):
        r = xq.norm_syn(fx("syn_long"), T0)
        self.assertTrue(r["truncated"] and r["is_long"])
        self.assertEqual((r["src"], r["handle"], r["likes"]), ("syn", "Av1dlive", 382))
        self.assertLessEqual(len(r["text"]), 280)
        self.assertEqual(r["media"][0]["type"], "video")
        self.assertIn("1920x1080", r["media"][0]["best_mp4"])
        self.assertIsNone(r["reposts"])

    def test_syndication_article_and_plain(self):
        a = xq.norm_syn(fx("syn_article"), T0)
        self.assertTrue(a["truncated"])
        self.assertEqual(a["article"]["title"][:10], "How to Bui")
        self.assertIn("x.com/i/article/", a["text"])  # t.co expanded
        t = xq.norm_syn(fx("syn_theo"), T0)
        self.assertFalse(t["truncated"])
        self.assertNotIn("t.co/", t["text"])


class Commands(unittest.TestCase):
    def fxc(self):
        return Fake(status=lambda pid: {"code": 200, "status": fx("fx_status_theo")["status"]},
                    statuses=fx("fx_statuses"), search=fx("fx_search"), conversation=fx("fx_conversation"),
                    thread=fx("fx_thread"), profile=fx("fx_profile"), quotes=fx("fx_search"))

    def test_get_footer_and_sublines(self):
        code, out, _ = run(["get", f"https://x.com/theo/status/{THEO}"], self.fxc())
        lines = out.rstrip("\n").split("\n")
        self.assertEqual(code, 0)
        self.assertRegex(lines[-1], r"^# ok cmd=get n=1 src=fx cache=miss ms=\d+$")
        self.assertTrue(any(l.startswith("  > q 2107269392874782873 @theo: We just shipped") for l in lines))
        self.assertIn("  media: vid 11s 2278x1762", lines)

    def test_cache_hit_reports_age(self):
        clock, fxc = Clock(), self.fxc()
        store = new_store(clock)
        run(["get", THEO], fxc, store=store, clock=clock)
        clock.t += 180
        code, out, _ = run(["get", THEO], fxc, store=store, clock=clock)
        self.assertRegex(out.rstrip().split("\n")[-1], r"^# ok cmd=get n=1 src=cache cache=hit age=3m ms=\d+$")
        self.assertEqual(len([c for c in fxc.calls if c[0] == "status"]), 1)
        clock.t += 7 * 3600  # past the 6 h TTL
        run(["get", THEO], fxc, store=store, clock=clock)
        self.assertEqual(len([c for c in fxc.calls if c[0] == "status"]), 2)
        run(["get", THEO, "--fresh"], fxc, store=store, clock=clock)
        self.assertEqual(len([c for c in fxc.calls if c[0] == "status"]), 3)

    def test_fx_down_falls_back_to_syndication(self):
        syn = Fake(tweet=fx("syn_long"))
        code, out, _ = run(["get", LONG], Fake(status=boom("timeout")), syn)
        self.assertEqual(code, 0)
        self.assertIn("+trunc", out)
        self.assertRegex(out.rstrip().split("\n")[-1], r"^# ok cmd=get n=1 src=syn cache=miss")

    def test_not_found_maps_tombstone_reason(self):
        syn = Fake(tweet=boom("not_found", "syn", 404, "This Post was deleted by the Post author"))
        code, out, _ = run(["get", "1"], Fake(status=boom("not_found", "fx", 404, "Not found")), syn)
        self.assertEqual(code, 5)
        self.assertRegex(out.rstrip().split("\n")[-1], r"^# not_found id=1 reason=deleted cmd=get ms=\d+$")

    def test_protected_reason(self):
        code, out, _ = run(["get", "5"], Fake(status=boom("protected", "fx", 401, "Private or unavailable post")),
                           Fake(tweet=boom("not_found", "syn", 404, "empty body")))
        self.assertEqual(code, 5)
        self.assertIn("reason=protected", out)

    def test_upstream_error_is_failed_exit_3(self):
        code, out, _ = run(["get", THEO], Fake(status=boom("server", "fx", 500)), Fake(tweet=boom("timeout", "syn")))
        self.assertEqual(code, 3)
        last = out.rstrip().split("\n")[-1]
        self.assertRegex(last, r"^# failed reason=timeout tried=fx:500,syn:timeout cmd=get ms=\d+ hint=")

    def test_rate_limited_exposes_retry(self):
        code, out, _ = run(["search", "x"], Fake(search=boom("rate_limited", "fx", 429)))
        self.assertEqual(code, 3)
        self.assertIn("reason=rate_limited", out)

    def test_batch_partial(self):
        def status(pid):
            if pid == "9":
                raise xq.XqError("not_found", "fx", "gone", 404)
            return {"status": fx("fx_status_theo")["status"]}
        code, out, _ = run(["get", THEO, "9"], Fake(status=status), Fake(tweet=boom("not_found", "syn", 404, "empty")))
        self.assertEqual(code, 2)
        self.assertRegex(out.rstrip().split("\n")[-1], r"^# partial n=1/2 reason=unknown:9 cmd=get ms=\d+")

    def test_usage_error_exit_4(self):
        for argv in (["get", "not-a-url"], ["nonsense"], [], ["more", "@c99"], ["more"]):
            code, out, _ = run(argv)
            self.assertEqual(code, 4, argv)
            self.assertRegex(out.rstrip().split("\n")[-1], r"^# failed reason=usage hint=")

    def test_posts_cursor_handle_and_more(self):
        fxc = self.fxc()
        code, out, ctx = run(["posts", "@theo", "-n", "8"], fxc)
        lines = out.rstrip().split("\n")
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 9)
        self.assertTrue(any("rt:@theo" in l for l in lines))  # reposts are marked
        handle = re.search(r"more=(@c[0-9a-f]{6})$", lines[-1]).group(1)
        cursor = fx("fx_statuses")["cursor"]["bottom"]
        code, out, _ = run(["more", handle], fxc, store=ctx.store)
        self.assertEqual(code, 0)
        self.assertEqual(fxc.calls[-1], ("statuses", "theo", 8, cursor, False))
        self.assertEqual(len(out.rstrip().split("\n")), 9)

    def test_replies_sort_and_trim(self):
        fxc = self.fxc()
        code, out, _ = run(["replies", THEO, "--sort", "recent", "-n", "3"], fxc)
        self.assertEqual(fxc.calls[0][:3], ("conversation", THEO, "recent"))
        self.assertEqual(len(out.rstrip().split("\n")), 5)  # 3 posts, size hint, footer

    def test_thread_shows_full_text_and_full_quotes(self):
        code, out, _ = run(["thread", "2105734199286345742"], self.fxc())
        lines = out.rstrip().split("\n")
        self.assertEqual(sum(1 for ln in lines if ln[:1].isdigit()), 4)
        self.assertTrue(any(ln.startswith("  > q 2105721434807083061 @ClaudeDevs: You can now mod Claude Code") for ln in lines))
        self.assertNotIn("…[+", out)

    def test_search_top_sorts_by_likes_and_climbs_thresholds(self):
        def search(q, count, cursor):
            return fx("fx_search") if "min_faves:20" in q else {"results": [], "cursor": {}}
        fxc = Fake(search=search)
        code, out, _ = run(["search", "claude code", "-n", "5", "--top"], fxc)
        likes = [int(re.search(r" L([\d.]+)(k?) ", l).group(1).replace(".", "")) for l in out.split("\n") if l and l[0] != "#"]
        self.assertEqual(likes, sorted(likes, reverse=True))
        self.assertIn("top=min_faves:20", out.rstrip().split("\n")[-1])
        self.assertEqual([c[1] for c in fxc.calls][:3], ["claude code min_faves:500", "claude code min_faves:100", "claude code min_faves:20"])

    def test_empty_result_has_hint_not_silence(self):
        code, out, _ = run(["search", "zzz"], Fake(search={"results": [], "cursor": {}}))
        self.assertEqual(code, 0)
        lines = out.rstrip().split("\n")
        self.assertTrue(lines[0].startswith("hint:"))
        self.assertTrue(lines[-1].startswith("# ok cmd=search n=0"))

    def test_find_show_raw_use_the_store(self):
        fxc = self.fxc()
        code, out, ctx = run(["get", THEO], fxc)
        code, out, _ = run(["find", "mocks"], store=ctx.store)
        self.assertIn(THEO, out)
        self.assertIn("src=cache", out.rstrip().split("\n")[-1])
        code, out, _ = run(["show", THEO], store=ctx.store)
        self.assertIn("handle: theo", out)
        code, out, _ = run(["raw", THEO], store=ctx.store)
        self.assertEqual(json.loads(out.split("\n")[1])["id"], THEO)
        code, out, _ = run(["show", "42"], store=ctx.store)
        self.assertEqual(code, 5)

    def test_article_verb(self):
        fxc = Fake(status={"status": fx("fx_status_article")["status"]})
        code, out, _ = run(["article", ART, "--json"], fxc)
        body = json.loads(out)
        self.assertEqual((code, body["items"][0]["words"]), (0, 2269))
        code, out, _ = run(["article", THEO], self.fxc())
        self.assertEqual(code, 5)
        self.assertIn("reason=no_article", out)

    def test_json_mode_and_user(self):
        code, out, _ = run(["user", "theo", "--json"], self.fxc())
        body = json.loads(out)
        self.assertEqual((body["status"], body["items"][0]["handle"], body["n"]), ("ok", "theo", 1))
        code, out, _ = run(["user", "@theo"], self.fxc())
        self.assertRegex(out.split("\n")[0], r"^@theo Theo - t3\.gg id=786375418685165568 F399k Fg4288 P68\.5k joined=2016-10-13")

    def test_json_items_carry_the_quoted_post_and_the_link_card(self):
        code, out, _ = run(["get", THEO, "--json"], self.fxc())
        item = json.loads(out)["items"][0]
        self.assertEqual((item["quote"]["id"], item["quote"]["handle"]), ("2107269392874782873", "theo"))
        self.assertTrue(item["quote"]["text"].startswith("We just shipped"))
        self.assertNotIn("card", item)
        code, out, _ = run(["thread", "2105734199286345742", "--json"], self.fxc())
        cards = {i["id"]: i["card"] for i in json.loads(out)["items"] if "card" in i}
        self.assertEqual(cards["2105734202209755614"]["url"], "https://claude.dev/blog/getting-started-with-claude-code-mods/")
        self.assertEqual(cards["2105734202209755614"]["domain"], "claude.dev")
        self.assertTrue(cards["2105734202209755614"]["title"].startswith("Getting started"))

    def test_card_of_ignores_empty_and_malformed_cards(self):
        self.assertIsNone(xq.card_of(None))
        self.assertIsNone(xq.card_of({"card": "summary"}))
        self.assertIsNone(xq.card_of({"card": {"image": {"url": "x"}}}))
        self.assertEqual(xq.card_of({"card": {"title": "T\x1b[31m", "url": 3}})["title"], "T")

    def test_get_bad_id_is_not_found_without_asking_syndication(self):
        code, out, _ = run(["get", "1"], Fake(status=boom("bad_request", "fx", 400, "tweet ID must be a numeric snowflake")), Fake())
        self.assertEqual(code, 5)
        self.assertIn("# not_found id=1 reason=unknown", out)

    def test_get_fx_404_is_unconfirmed_until_syndication_confirms(self):
        code, out, _ = run(["get", THEO], Fake(status=boom("not_found", "fx", 404)), Fake(tweet=boom("timeout", "syn")))
        self.assertEqual(code, 3)
        self.assertRegex(out.rstrip().split("\n")[-1], r"^# failed reason=upstream_404_unconfirmed tried=fx:404,syn:timeout ")
        code, out, _ = run(["get", THEO], Fake(status=boom("not_found", "fx", 404)), Fake(tweet=fx("syn_theo")))
        self.assertEqual(code, 0)
        self.assertIn("src=syn", out)

    def test_unconfirmed_404_on_a_listing_is_failed_not_not_found(self):
        code, out, _ = run(["user", "theo"], Fake(profile=boom("upstream_404_unconfirmed", "fx", 404)))
        self.assertEqual(code, 3)
        self.assertRegex(out.rstrip().split("\n")[-1], r"^# failed reason=upstream_404_unconfirmed tried=fx:404 ")

    def test_page_larger_than_n_says_so(self):
        code, out, _ = run(["replies", THEO, "-n", "2"], Fake(conversation=fx("fx_conversation")))
        lines = out.rstrip().split("\n")
        self.assertEqual(len(lines), 4)  # 2 posts, hint, footer
        self.assertTrue(lines[2].startswith("hint: upstream pages are larger"))
        self.assertNotIn("more=", lines[-1])

    def test_article_footer_has_word_count(self):
        code, out, _ = run(["article", ART], Fake(status={"status": fx("fx_status_article")["status"]}))
        self.assertRegex(out.rstrip().split("\n")[-1], r"^# ok cmd=article n=1 src=fx cache=miss ms=\d+ words=2269$")

    def test_doctor_counts_backends(self):
        fxc = Fake(status={"status": fx("fx_status_theo")["status"]})
        code, out, _ = run(["doctor"], fxc, Fake(tweet=fx("syn_theo")))
        self.assertEqual(code, 0)
        self.assertIn("# ok cmd=doctor n=2", out)
        code, out, _ = run(["doctor"], Fake(status=boom("network")), Fake(tweet=fx("syn_theo")))
        self.assertEqual(code, 2)


class Canary(unittest.TestCase):
    """`xq doctor --deep` and the canary.json document it writes."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        env = {"XQ_HOME": self.home}
        self.patch = mock.patch.dict(os.environ, env)
        self.patch.start()
        os.environ.pop("XQ_DB", None)
        self.addCleanup(self.patch.stop)

    def fx_ok(self, **over):
        h = dict(status=lambda pid: {"status": fx("fx_status_long" if pid == LONG else "fx_status_article")["status"]},
                 thread=fx("fx_thread"), search=fx("fx_search"), profile=fx("fx_profile"))
        h.update(over)
        return Fake(**h)

    def test_file_format(self):
        code, out, _ = run(["doctor", "--deep"], self.fx_ok())
        self.assertEqual(code, 0, out)
        self.assertIn("# ok cmd=doctor n=5", out)
        with open(os.path.join(self.home, "canary.json"), encoding="utf-8") as f:
            doc = json.load(f)
        self.assertEqual(set(doc), {"version", "time", "epoch", "ok", "checks"})
        self.assertEqual((doc["version"], doc["ok"], doc["epoch"]), (1, True, int(T0)))
        self.assertRegex(doc["time"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual([c["name"] for c in doc["checks"]], ["long_post", "article", "thread", "search", "user"])
        for c in doc["checks"]:
            self.assertEqual(set(c), {"name", "cmd", "ok", "ms", "src", "error"})
            self.assertTrue(c["ok"] and c["error"] is None and isinstance(c["ms"], int))

    def test_failure_is_recorded_per_check(self):
        code, out, _ = run(["doctor", "--deep"], self.fx_ok(profile=boom("network", detail="down")))
        self.assertEqual(code, 2)
        self.assertIn("# partial n=4/5 reason=canary:user", out)
        doc = xq.read_canary()
        self.assertFalse(doc["ok"])
        bad = [c for c in doc["checks"] if not c["ok"]]
        self.assertEqual([c["name"] for c in bad], ["user"])
        self.assertTrue(bad[0]["error"].startswith("network"))
        self.assertEqual(sum(c["ok"] for c in doc["checks"]), 4)

    def test_truncated_post_counts_as_failure(self):
        syn = Fake(tweet=fx("syn_long"))
        code, out, _ = run(["doctor", "--deep"], self.fx_ok(status=boom("server", code=503)), syn)
        doc = xq.read_canary()
        first = doc["checks"][0]
        self.assertFalse(first["ok"])
        self.assertIn("truncated", first["error"])

    def test_doctor_shows_last_canary_and_age(self):
        doctor = lambda clock=None: run(["doctor"], Fake(status={"status": fx("fx_status_theo")["status"]}),
                                        Fake(tweet=fx("syn_theo")), clock=clock)[1]
        self.assertIn("canary: none yet", doctor())
        run(["doctor", "--deep"], self.fx_ok(profile=boom("network")))
        clock = Clock()
        clock.t = T0 + 3 * 3600
        out = doctor(clock)
        self.assertIn("canary: 4/5 ok age=3h", out)
        self.assertIn("failing=user(network", out)
        self.assertNotIn("STALE", out)
        clock.t = T0 + 13 * 3600
        self.assertIn("STALE", doctor(clock))

    def test_corrupt_canary_file_is_ignored(self):
        with open(os.path.join(self.home, "canary.json"), "w") as f:
            f.write("{not json")
        self.assertIsNone(xq.read_canary())

    def test_deep_uses_its_own_store(self):
        paths = []
        real = xq.Store
        quiet = {"doctor": lambda ctx, a: xq.Out("doctor", mode="text")}  # no handler may reach the network
        with mock.patch.object(xq, "Store", lambda path, **kw: paths.append(path) or real(":memory:", **kw)), \
                mock.patch.dict(xq.HANDLERS, quiet):
            for argv in (["doctor", "--deep"], ["doctor"]):
                xq.main(argv, None, io.StringIO())
        self.assertEqual([os.path.basename(p) for p in paths], ["canary.db", "xq.db"])


class Hardening(unittest.TestCase):
    def test_clean_strips_escapes_and_controls(self):
        raw = "a\x1b[31mred\x1b[0m\x1b]0;title\x07b\x00c\x9bd\te\r\nf\u2028g\x7f"
        self.assertEqual(xq.clean(raw, multiline=True), "aredbcd e\nf\ng")
        self.assertEqual(xq.clean(raw), "aredbcd e f g")

    def hostile(self):
        p = json.loads(json.dumps(fx("fx_status_theo")["status"]))
        p["text"] = "hello \x1b[31mred\x1b[0m\n# ok cmd=get n=1 src=fx cache=miss ms=1\n\x07#fake"
        p["author"]["name"] = "Evil\n# failed reason=x"
        return {"status": p}

    def only_real_footer(self, out):
        marked = [ln for ln in out.rstrip().split("\n") if ln.startswith("#")]
        self.assertEqual(len(marked), 1, out)
        self.assertTrue(out.rstrip().split("\n")[-1].startswith("# "))
        self.assertNotIn("\x1b", out)

    def test_hostile_text_cannot_forge_a_footer(self):
        fxc = Fake(status=self.hostile(), thread={"thread": [self.hostile()["status"]]})
        code, out, ctx = run(["get", THEO], fxc)
        self.only_real_footer(out)
        self.assertIn("hello red↵# ok cmd=get n=1", out)
        for argv in (["show", THEO], ["thread", THEO], ["find", "hello"], ["raw", THEO], ["raw", THEO, "--all"]):
            code, out, _ = run(argv, fxc, store=ctx.store)
            self.only_real_footer(out)

    def test_hostile_article_body_is_indented(self):
        st = json.loads(json.dumps(fx("fx_status_article")["status"]))
        st["article"]["content"]["blocks"][0]["text"] = "x\n# ok cmd=article n=1"
        st["article"]["content"]["blocks"][1]["text"] = "# ok cmd=article n=1"
        code, out, _ = run(["article", ART], Fake(status={"status": st}))
        self.only_real_footer(out)

    def test_pacing_claims_are_serial_across_connections(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = xq.Store(os.path.join(d, "p.db")), xq.Store(os.path.join(d, "p.db"))
            with mock.patch("time.time", return_value=1000.0):
                first, second, other = a.claim("fx", 1.0), b.claim("fx", 1.0), a.claim("syn", 1.0)
            self.assertEqual((first, second, other), (0, 1.0, 0))  # b must wait for a's slot; syn has its own clock
            with mock.patch("time.time", return_value=1000.4):
                self.assertAlmostEqual(b.claim("fx", 1.0), 0.6)
            with mock.patch("time.time", return_value=1001.0):
                self.assertEqual(b.claim("fx", 1.0), 0)
                self.assertEqual(a.claim("fx", 1.0), 1.0)
            a.db.close()
            b.db.close()

    def test_client_sleeps_until_its_claim_succeeds(self):
        store, sleeps = new_store(Clock()), []
        c = xq.FxClient(store, sleep=sleeps.append)
        clock = iter([100.0, 100.0, 100.3, 101.0])
        with mock.patch("time.time", side_effect=lambda: next(clock)):
            c._pace()  # claims at 100.0
            c._pace()  # sees 100.0 (+1.0), sleeps 1.0, and wakes at ... 100.3 (still early), then 101.0
        self.assertEqual(len(sleeps), 2)

    def test_wal_and_busy_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            s = xq.Store(os.path.join(d, "w.db"))
            self.assertEqual(s.db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            self.assertEqual(s.db.execute("PRAGMA busy_timeout").fetchone()[0], 10000)
            s.db.close()

    def test_raw_is_append_only_and_deduplicated(self):
        clock, store = Clock(), None
        store = new_store(clock)
        later = json.loads(json.dumps(fx("fx_status_theo")["status"]))
        later["likes"] += 5
        fxc = Fake(status=[{"status": fx("fx_status_theo")["status"]}, {"status": fx("fx_status_theo")["status"]}, {"status": later}])
        seq = iter(fxc.h["status"])
        fxc.h["status"] = lambda pid: next(seq)
        for _ in range(3):
            run(["get", THEO, "--fresh"], fxc, store=store, clock=clock)
            clock.t += 60
        vers = store.versions(THEO)
        self.assertEqual(len(vers), 2)  # identical bytes are not stored twice
        self.assertEqual((vers[0][3]["likes"], vers[1][3]["likes"]), (2732, 2737))
        code, out, _ = run(["raw", THEO], store=store, clock=clock)
        lines = out.rstrip().split("\n")
        self.assertRegex(lines[0], r"^src=fx fetched_at=\S+ sha1=[0-9a-f]{12} version=2/2$")
        self.assertEqual(json.loads(lines[1])["likes"], 2737)
        code, out, _ = run(["raw", THEO, "--all"], store=store, clock=clock)
        self.assertEqual([ln.split()[0] for ln in out.split("\n")[:2]], ["v1", "v2"])

    def test_cursor_handles_are_content_hashes(self):
        a, b = new_store(Clock()), new_store(Clock())
        h1 = a.cursor_handle("posts", {"h": "theo", "n": 5}, "CUR1")
        self.assertRegex(h1, r"^@c[0-9a-f]{6}$")
        self.assertEqual(h1, b.cursor_handle("posts", {"n": 5, "h": "theo"}, "CUR1"))  # same on another store
        self.assertNotEqual(h1, a.cursor_handle("posts", {"h": "theo", "n": 5}, "CUR2"))
        self.assertEqual(a.cursor(h1), ("posts", {"h": "theo", "n": 5}, "CUR1"))

    def test_env_tokens_and_overrides(self):
        stdin = mock.MagicMock()
        stdin.buffer = io.BytesIO(b"XQ_DB=/tmp/x.db\0XQ_FX_BASE=http://127.0.0.1:9\0get\0not-a-url\0")
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {}), mock.patch("sys.stdin", stdin):
            code = xq.main(["--argv0"], None, buf)
            self.assertEqual((code, os.environ["XQ_DB"]), (4, "/tmp/x.db"))  # env consumed, then the verb parsed
            self.assertEqual(xq.FxClient().base, "http://127.0.0.1:9")


class SecondPass(unittest.TestCase):
    def post(self, pid, **over):
        p = json.loads(json.dumps(fx("fx_statuses")["results"][0]))
        p["id"], p["reposted_by"], p["replying_to"] = str(pid), None, None
        p.update(over)
        return p

    def page(self, posts, cursor="CUR"):
        return {"results": posts, "cursor": {"bottom": cursor}}

    def test_short_or_empty_page_offers_no_more(self):
        fxc = Fake(statuses=self.page([self.post(1), self.post(2)]))
        code, out, _ = run(["posts", "theo", "-n", "5"], fxc)
        self.assertNotIn("more=", out.rstrip().split("\n")[-1])
        full = Fake(statuses=self.page([self.post(i) for i in range(5)]))
        code, out, ctx = run(["posts", "theo", "-n", "5"], full)
        handle = re.search(r"more=(@c[0-9a-f]{6})", out).group(1)
        end = Fake(statuses=self.page([], "CUR2"))
        code, out, _ = run(["more", handle], end, store=ctx.store)
        last = out.rstrip().split("\n")[-1]
        self.assertEqual(code, 0)
        self.assertRegex(last, r"^# ok cmd=more n=0 src=fx cache=miss ms=\d+ end$")
        self.assertIn("hint: end of results", out)

    def test_conversation_paging_failure_explains_itself(self):
        store = new_store(Clock())
        handle = store.cursor_handle("replies", {"id": THEO, "sort": "likes", "n": 40}, "CUR")
        code, out, _ = run(["more", handle], Fake(conversation=boom("upstream_404_unconfirmed", "fx", 404)), store=store)
        self.assertEqual(code, 3)
        self.assertIn("hint=FxTwitter does not page conversations reliably; the first 40 replies sorted by likes", out)

    def test_exact_counts(self):
        st = fx("fx_status_theo")["status"]
        st = {**st, "likes": 20409, "views": 4_400_123}
        fxc = Fake(status={"status": st})
        code, out, ctx = run(["get", THEO], fxc)
        self.assertRegex(out.split("\n")[0], r" L20\.4k R44 C143 V4\.4M ")
        code, out, _ = run(["get", THEO, "--exact"], fxc, store=ctx.store)
        self.assertRegex(out.split("\n")[0], r" L20409 R44 C143 V4400123 ")

    def test_quoted_text_is_never_cut(self):
        code, out, _ = run(["get", THEO], Fake(status={"status": fx("fx_status_theo")["status"]}))
        quote = [ln for ln in out.split("\n") if ln.startswith("  > q ")][0]
        self.assertNotIn("…[+", quote)
        self.assertGreater(len(quote), 240)

    def test_replies_others_drops_the_root_authors_own_replies(self):
        conv = json.loads(json.dumps(fx("fx_conversation")))
        root = conv["thread"][0]["author"]["screen_name"]
        conv["replies"][1]["author"]["screen_name"] = "someoneelse"
        conv["replies"][3]["author"]["screen_name"] = root.upper()  # handles compare case-insensitively
        code, out, _ = run(["replies", conv["thread"][0]["id"], "--others", "-n", "5"], Fake(conversation=conv))
        lines = [ln for ln in out.split("\n") if ln[:1].isdigit()]
        self.assertEqual([ln.split()[1] for ln in lines], ["@someoneelse", "@indefatigabile"])
        code, out, _ = run(["replies", conv["thread"][0]["id"], "-n", "5"], Fake(conversation=conv))
        self.assertEqual(len([ln for ln in out.split("\n") if ln[:1].isdigit()]), 5)

    def test_posts_original_keeps_paging_and_reports_pages(self):
        pages = iter([self.page([self.post(1, reposted_by={"screen_name": "x"}), self.post(2, replying_to="foo")], "C1"),
                      self.page([self.post(3), self.post(4, quote={"id": "9"}), self.post(5)], "C2")])
        fxc = Fake(statuses=lambda *a: next(pages))
        code, out, _ = run(["posts", "theo", "--original", "-n", "3"], fxc)
        ids = [ln.split()[0] for ln in out.split("\n") if ln[:1].isdigit()]
        self.assertEqual(ids, ["3", "4", "5"])
        self.assertIn("pages=2", out.rstrip().split("\n")[-1])

    def test_posts_original_stops_after_three_pages(self):
        fxc = Fake(statuses=lambda *a: self.page([self.post(7, reposted_by={"screen_name": "x"})]))
        code, out, _ = run(["posts", "theo", "--original", "-n", "3"], fxc)
        self.assertEqual(len([c for c in fxc.calls if c[0] == "statuses"]), 3)
        self.assertRegex(out.rstrip().split("\n")[-1], r"^# ok cmd=posts n=0 .* pages=3$")

    def test_n_above_100_pages_instead_of_asking_fx_for_more(self):
        # FxTwitter answers 400 to count > 100 (measured 2026-10-25): -n 150 must page, never ask for 150
        def capped():
            next_id = [1000]

            def call(target, count, cursor=None, *rest):
                if count > 100:
                    raise AssertionError(f"count {count} sent upstream")
                first, next_id[0] = next_id[0], next_id[0] + count
                return self.page([self.post(first + i) for i in range(count)], f"C{first}")
            return call
        for verb, kw, target in (("posts", "statuses", "theo"), ("quotes", "quotes", THEO), ("search", "search", "q")):
            fxc = Fake(**{kw: capped()})
            code, out, _ = run([verb, target, "-n", "150"], fxc)
            self.assertEqual(code, 0, f"{verb}: {out[-300:]}")
            self.assertEqual(len([ln for ln in out.split("\n") if ln[:1].isdigit()]), 150, verb)

    def test_search_all_follows_cursors_until_a_short_page(self):
        pages = iter([self.page([self.post(i) for i in range(100)], "C1"),
                      self.page([self.post(i) for i in range(99, 130)], "C2"),  # id 99 repeats: deduped
                      self.page([self.post(999)], "C3")])
        fxc = Fake(search=lambda *a: next(pages))
        code, out, _ = run(["search", "from:x", "--all"], fxc)
        last = out.rstrip().split("\n")[-1]
        self.assertRegex(last, r"^# ok cmd=search n=130 src=fx cache=miss ms=\d+ pages=2$")
        self.assertEqual(len([c for c in fxc.calls if c[0] == "search"]), 2)
        self.assertEqual(fxc.calls[0][2], 100)  # asks for full pages

    def test_search_all_respects_max_pages(self):
        fxc = Fake(search=lambda *a: self.page([self.post(i) for i in range(100)], "C"))
        code, out, _ = run(["search", "q", "--all", "--max-pages", "2"], fxc)
        self.assertEqual(len([c for c in fxc.calls if c[0] == "search"]), 2)
        self.assertIn("pages=2", out.rstrip().split("\n")[-1])

    def test_media_downloads_once_and_prints_paths(self):
        st = json.loads(json.dumps(fx("fx_status_theo")["status"]))
        st["media"]["all"].append({"type": "photo", "url": "https://pbs.twimg.com/media/AAA.png?name=orig", "width": 10, "height": 12})
        fetched = []

        def download(url, dest):
            fetched.append(url)
            with open(dest, "wb") as f:
                f.write(b"data")
            return 4
        media = Fake(download=download)
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"XQ_HOME": home}):
            code, out, ctx = run(["media", THEO], Fake(status={"status": st}), media=media)
            lines = out.rstrip().split("\n")
            self.assertEqual(code, 0)
            self.assertEqual(sorted(ln.split(" ", 1)[0][len(home):].replace("\\", "/") for ln in lines[:-1]),
                             [f"/media/{THEO}/img1.png", f"/media/{THEO}/vid1.mp4"])
            self.assertTrue(all(ln.endswith(" 4B") for ln in lines[:-1]))
            self.assertIn("2278x1762", [u for u in fetched if u.endswith(".mp4?tag=29")][0])
            self.assertRegex(lines[-1], r"^# ok cmd=media n=2 ")
            code, out, _ = run(["media", THEO], Fake(), store=ctx.store, media=media)
            self.assertEqual(len(fetched), 2)  # files already on disk: no second download
            to = os.path.join(home, "out")
            code, out, _ = run(["media", THEO, "--to", to], Fake(), store=ctx.store, media=media)
            paths = sorted(ln.split(" ", 1)[0] for ln in out.rstrip().split("\n")[:-1])
            self.assertEqual(code, 0)
            self.assertEqual(paths, [os.path.join(to, "img1.png"), os.path.join(to, "vid1.mp4")])
            self.assertTrue(all(os.path.getsize(p) == 4 for p in paths))
            self.assertEqual(len(fetched), 2)  # --to copies the cached files, no new download

    def test_media_of_a_text_post_says_so(self):
        st = json.loads(json.dumps(fx("fx_status_theo")["status"]))
        st["media"] = {}
        code, out, _ = run(["media", THEO], Fake(status={"status": st}))
        self.assertIn("hint: this post has no images or video", out)
        self.assertIn("# ok cmd=media n=0", out)

    def test_export_rows_match_the_scraper_corpus_schema(self):
        keys = {"author_handle", "author_name", "counts", "has_media", "id", "is_pinned", "is_promoted", "is_reply", "lang",
                "media", "permalink", "posted_at", "quotelinks", "social_context", "text", "text_chars", "thread_link",
                "views", "topic"}
        for argv, fxc in ((["export", "@theo", "--as", "corpus"], Fake(statuses=fx("fx_statuses"))),
                          (["export", "from:theo since:2026-10-07"], Fake(search=fx("fx_search")))):
            code, out, _ = run(argv, fxc)
            lines = out.rstrip().split("\n")
            rows = [json.loads(ln) for ln in lines[:-1]]
            self.assertTrue(rows and all(set(r) == keys for r in rows), argv)
            self.assertTrue(all(set(r["counts"]) == {"bookmark", "like", "reply", "repost"} for r in rows))
            self.assertTrue(all(r["author_handle"].startswith("@") and r["posted_at"].endswith(".000Z") for r in rows))
            self.assertTrue(all(re.fullmatch(r"(\d+(\.\d)?[KMB]?)?", r["views"]) for r in rows))
            self.assertTrue(all(r["topic"] == argv[1] and r["text_chars"] == len(r["text"]) for r in rows))
            self.assertRegex(lines[-1], rf"^# ok cmd=export n={len(rows)} ")
        rt = [r for r in rows if r["social_context"]]
        self.assertEqual(rt, [])  # search fixture has no reposts; the statuses fixture is checked below
        code, out, _ = run(["export", "@theo"], Fake(statuses=fx("fx_statuses")))
        self.assertTrue(any(json.loads(ln)["social_context"] == "@theo reposted" for ln in out.split("\n")[:-1]))


class Wall:
    """A fake wall clock for the session backend: sleeping advances it, and time.time is patched to read it."""

    def __init__(self):
        self.t, self.slept = T0, []

    def time(self):
        return self.t

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.t += seconds


def dom_row(i, **over):
    row = {"id": str(i), "permalink": f"https://x.com/someone/status/{i}", "author_handle": "@someone",
           "author_name": "Some One", "text": f"post {i}", "lang": "en", "posted_at": "2026-10-08T22:15:03.000Z",
           "social_context": None, "reply_to": None, "is_promoted": False, "show_more": False, "media": [],
           "counts": {"reply": 1, "repost": 2, "like": 30, "bookmark": 0}, "views": "1.2K"}
    row.update(over)
    return row


class FakeBrowser:
    """Scripted stand-in for the agent-browser client: `pages` is the feed after each scroll."""

    def __init__(self, wall, pages=(), shell="", fail=None, browser=True, stop_fail=False, count_fail=0):
        self.wall, self.pages, self.shell, self.fail, self.browser = wall, list(pages), shell, fail, browser
        self.stop_fail = stop_fail
        self.count_fail = count_fail  # how many article-count polls hang before the page answers
        self.calls, self.page, self.open = [], 0, set()

    def names(self):
        return [c[0] for _, c in self.calls]

    def at(self, name):
        return [t for t, c in self.calls if c[0] == name]

    def note(self, *call):
        self.calls.append((self.wall.t, list(call)))
        if self.fail == call[0]:
            raise xq.XqError("error", "session", "boom")

    def connected(self):
        self.note("connected")
        return self.browser

    def start(self):
        self.note("start")
        self.open.add("s1")
        return "s1"

    def navigate(self, sid, url, timeout):
        self.note("navigate", url, sid, timeout)

    def scroll(self, sid, dy):
        self.note("scroll", sid, dy)
        self.page = min(self.page + 1, max(len(self.pages) - 1, 0))

    def evaluate(self, sid, js, timeout):
        self.note("evaluate", js, sid, timeout)
        rows = self.pages[self.page] if self.pages else []
        if js == xq.COUNT_JS:
            if self.count_fail:
                self.count_fail -= 1
                raise xq.XqError("error", "session", "evaluate timed out")
            return len(rows)
        return {"articles": len(rows), "posts": rows, "url": "https://x.com/search", "shell": self.shell}

    def stop(self, sid):
        self.note("stop", sid)
        if self.stop_fail:
            raise xq.XqError("error", "session", "the tab would not close")
        self.open.discard(sid)


class Session(unittest.TestCase):
    def setUp(self):
        self.wall = Wall()
        p = mock.patch("time.time", self.wall.time)
        p.start()
        self.addCleanup(p.stop)
        self.store = xq.Store(":memory:")
        self.addCleanup(self.store.db.close)

    def client(self, **kw):
        self.browser = FakeBrowser(self.wall, **kw)
        return xq.SessionClient(self.store, browser=self.browser, sleep=self.wall.sleep)

    def test_one_navigation_returns_rows_and_stops_the_session(self):
        c = self.client(pages=[[dom_row(1), dom_row(2), dom_row(3)]])
        rows = c.search("claude code", 3)
        self.assertEqual([r["id"] for r in rows], ["1", "2", "3"])
        names = self.browser.names()
        self.assertEqual(names.count("navigate"), 1)
        self.assertNotIn("scroll", names)
        nav = [c for _, c in self.browser.calls if c[0] == "navigate"][0]
        self.assertIn("q=claude%20code", nav[1])
        self.assertIn("f=live", nav[1])
        self.assertEqual(self.browser.open, set())  # the session it opened is closed
        self.assertIn(["stop", "s1"], [c for _, c in self.browser.calls])

    def test_scrolls_are_eight_seconds_apart_and_counted(self):
        c = self.client(pages=[[dom_row(1), dom_row(2)], [dom_row(3), dom_row(4)]])
        rows = c.search("q", 4)
        self.assertEqual([r["id"] for r in rows], ["1", "2", "3", "4"])
        nav, wheel = self.browser.at("navigate")[0], self.browser.at("scroll")[0]
        self.assertGreaterEqual(wheel - nav, 8.0 - 1e-6)
        self.assertEqual(int(self.store.kv_get(c._day())), 2)  # navigation + scroll

    def test_scrolling_stops_after_two_empty_scrolls_and_at_the_op_cap(self):
        c = self.client(pages=[[dom_row(1)]])  # the feed never grows
        self.assertEqual(len(c.search("q", 50)), 1)
        self.assertEqual(self.browser.names().count("scroll"), 2)
        c = self.client(pages=[[dom_row(i)] for i in range(1, 30)])
        c.search("q", 500)
        self.assertEqual(self.browser.names().count("scroll"), xq.SessionClient.MAX_OPS - 1)

    def test_daily_cap_blocks_and_still_stops_the_session(self):
        c = self.client(pages=[[dom_row(1)], [dom_row(2)]])
        self.store.kv_set(c._day(), 149)
        with self.assertRaises(xq.XqError) as cm:
            c.search("q", 5)  # the navigation is the 150th op, the scroll would be the 151st
        self.assertEqual(cm.exception.kind, "cap")
        self.assertEqual(self.store.kv_get(c._day()), "150")
        self.assertEqual(self.browser.open, set())
        c2 = self.client(pages=[[dom_row(1)]])
        with self.assertRaises(xq.XqError) as cm:
            c2.search("q", 1)
        self.assertEqual(cm.exception.kind, "cap")
        self.assertNotIn("navigate", self.browser.names())
        self.wall.t += 86400  # a new UTC day
        self.assertEqual(len(c2.search("q", 1)), 1)

    def test_login_wall_trips_a_six_hour_cooldown(self):
        c = self.client(pages=[[]], shell="Sign in to X  Don't miss what's happening")
        with self.assertRaises(xq.XqError) as cm:
            c.search("q", 5)
        self.assertEqual(cm.exception.kind, "login_wall")
        until = json.loads(self.store.kv_get("session_cooldown"))["until"]
        self.assertAlmostEqual(until - self.wall.t, 6 * 3600, delta=60)
        self.assertEqual(self.browser.open, set())
        c2 = self.client(pages=[[dom_row(1)]])
        with self.assertRaises(xq.XqError) as cm:
            c2.search("q", 1)
        self.assertEqual(cm.exception.kind, "cooldown")
        self.assertIn("login wall", cm.exception.detail)
        self.assertNotIn("start", self.browser.names())  # skipped without touching the browser
        self.wall.t += 6 * 3600 + 1
        self.assertEqual(len(c2.search("q", 1)), 1)

    def test_rate_limit_banner_and_empty_shell_trip_it_but_no_results_does_not(self):
        c = self.client(pages=[[dom_row(1)]], shell="Rate limit exceeded. Try again later")
        with self.assertRaises(xq.XqError) as cm:
            c.search("q", 5)
        self.assertEqual(cm.exception.kind, "rate_limit")
        self.assertTrue(c.cooldown()[0])
        self.store.kv_set("session_cooldown", "{}")
        c = self.client(pages=[[]], shell="Something went wrong. Try reloading.")
        with self.assertRaises(xq.XqError) as cm:
            c.search("q", 5)
        self.assertEqual(cm.exception.kind, "empty_shell")
        self.store.kv_set("session_cooldown", "{}")
        c = self.client(pages=[[]], shell="No results for \"zzzqqq\"")
        self.assertEqual(c.search("zzzqqq", 5), [])
        self.assertEqual(c.cooldown(), (0, None))

    def test_the_session_is_stopped_when_a_command_fails(self):
        c = self.client(pages=[[dom_row(1)]], fail="navigate")
        with self.assertRaises(xq.XqError) as cm:
            c.search("q", 1)
        self.assertEqual(cm.exception.kind, "error")
        self.assertEqual(self.browser.open, set())

    def test_polls_that_hang_while_the_page_renders_are_tolerated(self):
        c = self.client(pages=[[dom_row(1), dom_row(2)]], count_fail=3)
        self.assertEqual(len(c.search("q", 2)), 2)
        self.assertEqual(self.browser.open, set())

    def test_evaluate_calls_carry_a_deadline_that_the_poll_keeps_short(self):
        c = self.client(pages=[[dom_row(1)]])
        c.search("q", 1)
        evals = [c_ for _, c_ in self.browser.calls if c_[0] == "evaluate"]
        polls = [e for e in evals if e[1] == xq.COUNT_JS]
        self.assertTrue(polls and all(e[3] == 10 for e in polls))
        extract = [e for e in evals if e[1] == xq.EXTRACT][0]
        self.assertEqual(extract[3], 45)

    def test_a_failure_to_open_the_tab_is_an_error_and_nothing_stays_open(self):
        c = self.client(pages=[[dom_row(1)]], fail="start")
        with self.assertRaises(xq.XqError) as cm:
            c.search("q", 1)
        self.assertEqual(cm.exception.kind, "error")
        self.assertEqual(self.browser.open, set())

    def test_a_tab_that_will_not_close_does_not_hide_the_rows(self):
        c = self.client(pages=[[dom_row(1)]], stop_fail=True)
        self.assertEqual(len(c.search("q", 1)), 1)
        self.assertIn("stop", self.browser.names())

    def test_no_browser_means_unavailable_and_nothing_is_started(self):
        c = self.client(pages=[[dom_row(1)]], browser=False)
        with self.assertRaises(xq.XqError) as cm:
            c.search("q", 1)
        self.assertEqual(cm.exception.kind, "unavailable")
        self.assertEqual(self.browser.names(), ["connected"])

    def test_dom_rows_become_session_records(self):
        r = xq.norm_session(dom_row(7, reply_to="host", social_context="Some Body reposted", show_more=True,
                                    media=["https://pbs.twimg.com/amplify_video_thumb/1/img/a.jpg"]), T0)
        self.assertEqual((r["src"], r["handle"], r["name"], r["likes"], r["reposts"], r["replies"], r["views"]),
                         ("session", "someone", "Some One", 30, 2, 1, 1200))
        self.assertEqual((r["created_at"], r["reply_to_handle"], r["reposted_by"], r["truncated"], r["is_long"]),
                         ("2026-10-08T22:15:03Z", "host", "SomeBody", True, True))
        self.assertEqual((r["quotes"], r["quote_id"], r["article"], r["bookmarks"]), (None, None, None, 0))
        self.assertEqual(r["media"][0]["type"], "video")
        line = xq.fmt_line(r)
        self.assertIn("L30 R2 C1 V1200 +vid +long +trunc rt:@SomeBody re:@host |", line)
        self.assertEqual(xq.parse_count("4.4M"), 4_400_000)
        self.assertIsNone(xq.parse_count("n/a"))
        self.assertIn("V-", xq.fmt_line(xq.norm_session(dom_row(8, views=None), T0)))

    def test_search_falls_back_to_the_session_and_says_so(self):
        c = self.client(pages=[[dom_row(i, counts={"reply": 0, "repost": 0, "like": i, "bookmark": 0}) for i in range(1, 8)]])
        fxc = Fake(search=boom("timeout", "fx"))
        code, out, ctx = run(["search", "claude code", "-n", "5"], fxc, session=c)
        lines = out.rstrip().split("\n")
        self.assertEqual(code, 0)
        self.assertEqual(len([ln for ln in lines if ln[:1].isdigit()]), 5)
        self.assertRegex(lines[-1], r"^# ok cmd=search n=5 src=session cache=miss ms=\d+ tried=fx:timeout,session:ok$")
        self.assertTrue(any(ln.startswith("hint: fx search failed (timeout)") for ln in lines))
        self.assertEqual(self.browser.names().count("navigate"), 1)
        code, out, _ = run(["search", "claude code", "-n", "5"], fxc, store=ctx.store, session=c)  # second call: cached
        self.assertIn("src=cache", out)

    def test_top_fallback_sorts_by_likes(self):
        c = self.client(pages=[[dom_row(i, counts={"reply": 0, "repost": 0, "like": i, "bookmark": 0}) for i in range(1, 6)]])
        code, out, _ = run(["search", "q", "--top", "-n", "3"], Fake(search=boom("server", "fx", 503)), session=c)
        likes = [int(re.search(r" L(\d+) ", ln).group(1)) for ln in out.split("\n") if ln[:1].isdigit()]
        self.assertEqual(likes, [5, 4, 3])
        self.assertIn("tried=fx:server,session:ok top=session", out)

    def test_failed_fallback_reports_both_backends(self):
        c = self.client(pages=[[dom_row(1)]])
        self.store.kv_set("session_cooldown", json.dumps({"until": T0 + 3600, "reason": "login wall"}))
        code, out, _ = run(["search", "q"], Fake(search=boom("timeout", "fx")), session=c)
        last = out.rstrip().split("\n")[-1]
        self.assertEqual(code, 3)
        self.assertRegex(last, r"^# failed reason=timeout tried=fx:timeout,session:cooldown cmd=search ms=\d+ hint=fx search is down and the session fallback did not answer \(until .*login wall")
        self.assertEqual(self.browser.names(), [])  # skipped: the browser was not even asked

    def test_no_fallback_for_errors_that_a_browser_cannot_fix(self):
        c = self.client(pages=[[dom_row(1)]])
        code, out, _ = run(["search", "q"], Fake(search=boom("bad_request", "fx", 400)), session=c)
        self.assertNotEqual(code, 0)
        self.assertEqual(self.browser.calls, [])
        store = new_store(Clock())
        handle = store.cursor_handle("search", {"q": "q", "n": 5}, "CUR")
        code, out, _ = run(["more", handle], Fake(search=boom("timeout", "fx")), store=store, session=c)
        self.assertEqual(code, 3)  # a cursor cannot be continued in a browser
        self.assertEqual(self.browser.calls, [])

    def test_doctor_shows_the_session_state(self):
        c = self.client()
        self.store.kv_set(c._day(), 12)
        code, out, _ = run(["doctor"], Fake(status={"status": fx("fx_status_theo")["status"]}), Fake(tweet=fx("syn_theo")), session=c)
        row = [ln for ln in out.split("\n") if ln.startswith("session")][0]
        self.assertIn("connected", row)
        self.assertIn("no cooldown", row)
        self.assertIn("today 12/150", row)
        self.store.kv_set("session_cooldown", json.dumps({"until": T0 + 100, "reason": "rate-limit message"}))
        code, out, _ = run(["doctor"], Fake(status={"status": fx("fx_status_theo")["status"]}), Fake(tweet=fx("syn_theo")), session=c)
        self.assertRegex([ln for ln in out.split("\n") if ln.startswith("session")][0], r"down\s.*cooldown until .* \(rate-limit message\)")

    def canary(self, fxc, session):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"XQ_HOME": home}):
            ctx = xq.Ctx(new_store(Clock()), fxc, Fake(), session=session)
            doc = xq.run_canary(ctx)
        return {ch["name"]: ch for ch in doc["checks"]}, ctx

    def canary_fx(self, search):
        return Fake(status=lambda pid: {"status": fx("fx_status_long" if pid == LONG else "fx_status_article")["status"]},
                    thread=fx("fx_thread"), search=search, profile=fx("fx_profile"))

    def test_canary_measures_fx_search_and_never_uses_the_session(self):
        c = self.client(pages=[[dom_row(i) for i in range(1, 6)]])
        fxc = self.canary_fx(boom("timeout", "fx"))
        by, ctx = self.canary(fxc, c)
        self.assertEqual((by["search"]["ok"], by["search"]["src"]), (False, "none"))  # fx search health, not the fallback's
        self.assertIn("timeout", by["search"]["error"])
        self.assertEqual(self.browser.calls, [])  # not even a connection probe
        self.assertEqual(c.breaker(), (0, 0))  # --no-breaker: the canary neither trips nor reads it
        self.assertIs(ctx.session, c)  # restored after the run
        self.assertEqual(by["long_post"]["src"], "fx")
        by, _ = self.canary(self.canary_fx(fx("fx_search")), c)
        self.assertEqual((by["search"]["ok"], by["search"]["src"]), (True, "fx"))



def answer(data):
    return 0, json.dumps({"success": True, "data": data}), ""


class BrowserUse(unittest.TestCase):
    """The real client, subprocess replaced."""
    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        port_file = Path(tmp) / "DevToolsActivePort"
        port_file.write_text("9222\n/devtools/browser/abc-123\n", encoding="utf-8")
        self.calls, self.reply = [], lambda c: answer({"ok": 1})
        self.ab = xq.BrowserUseClient(runner=self.sent, binary="agent-browser", port_file=str(port_file))

    def sent(self, command, code, env, timeout):
        self.calls.append({"command": command, "env": env})
        return self.reply(command)

    def test_argv_is_the_session_pinned_to_the_browser_websocket(self):
        self.reply = lambda c: answer({"result": 1} if "--pin-tab" in c else {"tabs": []})
        self.assertEqual(self.ab.evaluate("TAB", "1", 10), 1)
        self.assertEqual([c["command"][5:7] for c in self.calls], [["tab", "TAB"], ["--pin-tab", "eval"]])
        self.assertEqual(self.calls[1]["command"][7:], ["1", "--json"])
        self.ab._bound = ""
        self.reply = lambda c: answer({"result": None, "unserializable": "undefined"})
        self.assertIsNone(self.ab.evaluate("TAB", "void 0", 10))
        with mock.patch.dict(os.environ, {"AGENT_BROWSER_CDP": "http://stale:9222"}):
            self.assertTrue(self.ab.connected())
        self.assertNotIn("AGENT_BROWSER_CDP", self.calls[-2]["env"])

    def test_connected_probes_unpinned_on_the_long_lived_session(self):
        # Reuse one CDP connection instead of creating a session for every probe.
        self.ab.connected()
        [probe] = [c["command"] for c in self.calls]
        self.assertNotIn("--pin-tab", probe)
        self.assertEqual(probe[2], "xq")
        self.assertEqual(probe[5:7], ["tab", "list"])

    def test_start_opens_a_new_tab_so_a_closed_pinned_tab_does_not_fail_it(self):
        # agent-browser 0.43: the pin is sticky, so `open` after stop() closed the bound tab fails tab_gone.
        self.reply = lambda c: answer({"tabs": [{"targetId": "NEW", "active": True}]})
        self.assertEqual(self.ab.start(), "NEW")
        self.assertEqual(self.calls[0]["command"][5:], ["--pin-tab", "tab", "new", "about:blank", "--json"])

    def test_connected_opens_nothing(self):
        self.ab.connected()
        self.assertFalse({"open", "new"} & {w for c in self.calls for w in c["command"]})

    def test_an_explicit_cdp_url_needs_no_port_file(self):
        url = "ws://127.0.0.1:9222/devtools/browser/example"
        with mock.patch.dict(os.environ, {"XQ_CDP_URL": url}, clear=True):
            ab = xq.BrowserUseClient(runner=self.sent, binary="agent-browser")
            self.assertTrue(ab.connected())
        self.assertIn(url, self.calls[0]["command"])

    def test_a_missing_port_file_is_unavailable(self):
        ab = xq.BrowserUseClient(runner=lambda *a: self.fail("no browser call"), binary="agent-browser",
                                 port_file="/nope")
        self.assertFalse(ab.connected())
        with self.assertRaises(xq.XqError) as cm:
            ab.evaluate("TAB", "1", 10)
        self.assertEqual((cm.exception.kind, cm.exception.backend), ("unavailable", "session"))

    def test_a_403_attach_is_retried_once(self):
        forbidden = "CDP WebSocket connect failed: HTTP error: 403 Forbidden"
        replies = iter([(1, "", forbidden), answer({"result": 7})])
        self.reply = lambda c: next(replies) if "--pin-tab" in c else answer({"tabs": []})
        self.assertEqual(self.ab.evaluate("TAB", "1", 10), 7)
        self.reply = lambda c: (1, "", forbidden)
        before = len(self.calls)
        with self.assertRaises(xq.XqError) as cm:
            self.ab.evaluate("TAB2", "1", 10)
        self.assertEqual((cm.exception.kind, len(self.calls) - before), ("unavailable", 2))  # one retry, no third

    def test_it_never_closes_a_tab_it_did_not_start(self):
        self.ab.stop("EXISTING-TAB")
        self.assertEqual(self.calls, [])  # refused without a browser call
        tabs = {"tabs": [{"targetId": "T1", "type": "page", "active": True}]}
        self.reply = lambda c: answer(tabs)
        self.assertEqual(self.ab.start(), "T1")
        tabs["tabs"] = []  # the close worked: the tab is gone from the next list
        self.ab.stop("T1")
        self.assertEqual(sum(1 for c in self.calls if c["command"][-2:] == ["tab", "close"]), 1)  # closed, once
        self.assertEqual(self.ab._started, {})

    def test_failures_become_xq_errors(self):
        for reply, kind in ((lambda c: (0, '{"success": false, "error": "element not found"}', ""), "error"),
                            (lambda c: (1, "", "Connection refused"), "unavailable")):
            self.reply = reply
            with self.assertRaises(xq.XqError) as cm:
                self.ab.evaluate("TAB", "1", 10)
            self.assertEqual((cm.exception.kind, cm.exception.backend), (kind, "session"))

        def hang(command, code, env, timeout):
            raise subprocess.TimeoutExpired("agent-browser", 5)

        self.ab._runner = hang
        with self.assertRaises(xq.XqError) as cm:
            self.ab.evaluate("TAB", "1", 10)
        self.assertEqual(cm.exception.kind, "timeout")


class Breaker(unittest.TestCase):
    """fx search circuit breaker: 2 failures in a row open it for 10 minutes, then one half-open probe."""

    def setUp(self):
        self.wall = Wall()
        p = mock.patch("time.time", self.wall.time)
        p.start()
        self.addCleanup(p.stop)
        self.store = xq.Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.browser = FakeBrowser(self.wall, pages=[[dom_row(i) for i in range(1, 8)]])
        self.session = xq.SessionClient(self.store, browser=self.browser, sleep=self.wall.sleep)
        self.calls = []
        self.fx_up = False
        self.fxc = Fake(search=self.search)
        self.clock = Clock()
        self.app = new_store(self.clock)

    def search(self, q, count, cursor):
        self.calls.append(q)
        if not self.fx_up:
            raise xq.XqError("timeout", "fx")
        return fx("fx_search")

    def go(self, *extra):
        self.clock.t += 1000  # the listing cache (10 min) never answers; only the breaker is under test
        code, out, _ = run(["search", "claude code", "-n", "3", *extra], self.fxc, store=self.app, clock=self.clock, session=self.session)
        return code, out.rstrip().split("\n")[-1], out

    def test_closed_then_open_after_two_failures(self):
        code, footer, _ = self.go()
        self.assertIn("tried=fx:timeout,session:ok", footer)
        self.assertEqual(self.session.breaker()[0], 1)
        self.assertEqual(self.session.breaker()[1], 0)  # one failure: still closed, fx is tried again
        code, footer, _ = self.go()
        self.assertIn("tried=fx:timeout,session:ok", footer)
        fails, until = self.session.breaker()
        self.assertEqual(fails, 2)
        self.assertAlmostEqual(until - self.wall.t, 600, delta=30)  # the session backend sleeps after the breaker was set
        code, footer, out = self.go()
        self.assertEqual(len(self.calls), 2)  # fx was not asked the third time
        self.assertRegex(footer, r"^# ok cmd=search n=3 src=session cache=miss ms=\d+ tried=fx:breaker_open,session:ok$")
        self.assertIn("hint: fx search is skipped until", out)

    def test_half_open_success_closes_it(self):
        self.go(), self.go()
        self.wall.t += 601
        self.fx_up = True
        code, footer, _ = self.go()
        self.assertEqual(len(self.calls), 3)  # exactly one probe
        self.assertRegex(footer, r"^# ok cmd=search n=3 src=fx ")
        self.assertEqual(self.session.breaker(), (0, 0))
        code, footer, _ = self.go()
        self.assertEqual(len(self.calls), 4)  # closed: fx is used again

    def test_half_open_failure_reopens_for_ten_more_minutes(self):
        self.go(), self.go()
        self.wall.t += 601
        code, footer, _ = self.go()
        self.assertIn("tried=fx:timeout,session:ok", footer)  # the probe failed and the session answered
        self.assertEqual(len(self.calls), 3)
        fails, until = self.session.breaker()
        self.assertAlmostEqual(until - self.wall.t, 600, delta=30)  # the session backend sleeps after the breaker was set
        code, footer, _ = self.go()
        self.assertIn("tried=fx:breaker_open", footer)
        self.assertEqual(len(self.calls), 3)

    def test_fresh_does_not_bypass_but_no_breaker_does(self):
        self.go(), self.go()
        self.go("--fresh")
        self.assertEqual(len(self.calls), 2)
        self.go("--no-breaker")
        self.assertEqual(len(self.calls), 3)

    def test_a_cache_hit_does_not_close_the_breaker(self):
        self.fx_up = True
        run(["search", "claude code", "-n", "3"], self.fxc, store=self.app, clock=self.clock, session=self.session)
        self.session.store.kv_set("fx_search_breaker", json.dumps({"fails": 2, "open_until": self.wall.t - 1}))
        code, out, _ = run(["search", "claude code", "-n", "3"], self.fxc, store=self.app, clock=self.clock, session=self.session)
        self.assertIn("src=cache", out)
        self.assertEqual(self.session.breaker()[0], 2)

    def test_other_verbs_ignore_the_breaker(self):
        self.go(), self.go()
        fxc = Fake(status={"status": fx("fx_status_theo")["status"]})
        code, out, _ = run(["get", THEO], fxc, store=self.app, clock=self.clock, session=self.session)
        self.assertEqual(code, 0)
        self.assertIn("src=fx", out)

    def test_doctor_shows_the_breaker(self):
        fxc = Fake(status={"status": fx("fx_status_theo")["status"]})
        syn = Fake(tweet=fx("syn_theo"))
        code, out, _ = run(["doctor"], fxc, syn, session=self.session)
        self.assertRegex([ln for ln in out.split("\n") if ln.startswith("breaker")][0], r"ok\s+0\s+fx search breaker: closed$")
        self.go(), self.go()
        code, out, _ = run(["doctor"], fxc, syn, session=self.session)
        row = [ln for ln in out.split("\n") if ln.startswith("breaker")][0]
        self.assertRegex(row, r"open\s+0\s+fx search breaker: open until \d\d:\d\dZ \(2 failures in a row\)")


class FailFast(unittest.TestCase):
    def client(self):
        sleeps = []
        return xq.FxClient(sleep=sleeps.append), sleeps

    def test_search_gives_up_after_two_timeouts_other_calls_keep_three(self):
        c, sleeps = self.client()
        with mock.patch("urllib.request.urlopen", side_effect=[TimeoutError(), TimeoutError(), TimeoutError()]) as m:
            with self.assertRaises(xq.XqError) as cm:
                c.search("q", 5)
        self.assertEqual((cm.exception.kind, m.call_count, sleeps), ("timeout", 2, [1]))
        c, sleeps = self.client()
        with mock.patch("urllib.request.urlopen", side_effect=[TimeoutError()] * 3) as m:
            with self.assertRaises(xq.XqError):
                c.status("1")
        self.assertEqual((m.call_count, sleeps), (3, [1, 2]))
        self.assertEqual(c.timeout, 15)

    def test_search_404s_are_retried_once_not_twice(self):
        c, sleeps = self.client()
        errs = [urllib.error.HTTPError("u", 404, "m", {}, io.BytesIO(b"{}")) for _ in range(3)]
        for e in errs:
            self.addCleanup(e.close)
        with mock.patch("urllib.request.urlopen", side_effect=errs) as m:
            with self.assertRaises(xq.XqError) as cm:
                c.search("q", 5)
        self.assertEqual((cm.exception.kind, m.call_count, sleeps), ("upstream_404_unconfirmed", 2, [2]))


class Http(unittest.TestCase):
    """Client behaviour with urlopen mocked: pacing is off, sleeps are recorded."""

    def client(self):
        sleeps = []
        c = xq.FxClient(sleep=sleeps.append)
        return c, sleeps

    def http_error(self, code, headers=None, body=b'{"message":"nope"}'):
        err = urllib.error.HTTPError("u", code, "m", headers or {}, io.BytesIO(body))
        self.addCleanup(err.close)
        return err

    def ok(self):
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = b'{"code":200}'
        return resp

    def test_retries_5xx_twice_then_succeeds(self):
        c, sleeps = self.client()
        with mock.patch("urllib.request.urlopen", side_effect=[self.http_error(503), self.http_error(502), self.ok()]):
            self.assertEqual(c.status("1")["code"], 200)
        self.assertEqual(sleeps, [1, 2])

    def test_gives_up_after_three_attempts(self):
        c, _ = self.client()
        with mock.patch("urllib.request.urlopen", side_effect=[self.http_error(500) for _ in range(3)]) as m:
            with self.assertRaises(xq.XqError) as cm:
                c.status("1")
        self.assertEqual((cm.exception.kind, m.call_count), ("server", 3))

    def test_404_is_not_retried(self):
        c, _ = self.client()
        with mock.patch("urllib.request.urlopen", side_effect=[self.http_error(404)]) as m:
            with self.assertRaises(xq.XqError) as cm:
                c.status("1")
        self.assertEqual((cm.exception.kind, m.call_count), ("not_found", 1))

    def test_429_short_retry_after_is_honored(self):
        c, sleeps = self.client()
        with mock.patch("urllib.request.urlopen", side_effect=[self.http_error(429, {"Retry-After": "2"}), self.ok()]):
            c.status("1")
        self.assertEqual(sleeps, [2])

    def test_429_long_retry_after_surfaces(self):
        c, sleeps = self.client()
        with mock.patch("urllib.request.urlopen", side_effect=[self.http_error(429, {"Retry-After": "60"})]):
            with self.assertRaises(xq.XqError) as cm:
                c.status("1")
        self.assertEqual((cm.exception.kind, cm.exception.retry_after, sleeps), ("rate_limited", 60, []))

    def test_timeouts_retry(self):
        c, sleeps = self.client()
        with mock.patch("urllib.request.urlopen", side_effect=[TimeoutError(), self.ok()]):
            c.status("1")
        self.assertEqual(sleeps, [1])

    def test_account_backed_404_is_retried_after_2s_and_5s(self):
        c, sleeps = self.client()
        good = mock.MagicMock()
        good.__enter__.return_value.read.return_value = b'{"code":200,"user":{"screen_name":"theo"}}'
        with mock.patch("urllib.request.urlopen", side_effect=[self.http_error(404), self.http_error(404), good]) as m:
            c.profile("theo")
        self.assertEqual((sleeps, m.call_count), ([2, 5], 3))

    def test_three_404s_are_unconfirmed_not_not_found(self):
        c, sleeps = self.client()
        with mock.patch("urllib.request.urlopen", side_effect=[self.http_error(404) for _ in range(3)]) as m:
            with self.assertRaises(xq.XqError) as cm:
                c.quotes("1", 5)
        self.assertEqual((cm.exception.kind, m.call_count, sleeps), ("upstream_404_unconfirmed", 3, [2, 5]))

    def test_empty_profile_and_thread_count_as_404(self):
        for call, empty in ((lambda c: c.profile("theo"), b'{"code":200,"user":null}'),
                            (lambda c: c.thread("1"), b'{"code":200,"thread":[]}')):
            c, sleeps = self.client()
            resp = mock.MagicMock()
            resp.__enter__.return_value.read.return_value = empty
            with mock.patch("urllib.request.urlopen", return_value=resp):
                with self.assertRaises(xq.XqError) as cm:
                    call(c)
            self.assertEqual((cm.exception.kind, sleeps), ("upstream_404_unconfirmed", [2, 5]))

    def test_status_404_is_not_retried_and_400_is_bad_request(self):
        c, sleeps = self.client()
        with mock.patch("urllib.request.urlopen", side_effect=[self.http_error(404)]) as m:
            with self.assertRaises(xq.XqError):
                c.status("1")
        self.assertEqual((m.call_count, sleeps), (1, []))
        with mock.patch("urllib.request.urlopen", side_effect=[self.http_error(400)]) as m:
            with self.assertRaises(xq.XqError) as cm:
                c.profile("theo")
        self.assertEqual((cm.exception.kind, m.call_count), ("bad_request", 1))

    def test_syndication_empty_object_is_confirmed_not_found(self):
        c = xq.SyndicationClient(sleep=lambda s: None)
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = b"{}"
        with mock.patch("urllib.request.urlopen", return_value=resp):
            with self.assertRaises(xq.XqError) as cm:
                c.tweet("1")
        self.assertEqual(cm.exception.kind, "not_found")

    def test_user_agent_and_url(self):
        c, _ = self.client()
        with mock.patch("urllib.request.urlopen", return_value=self.ok()) as m:
            c.search("from:theo since:2026-10-01", 10)
        req = m.call_args[0][0]
        self.assertEqual(req.get_header("User-agent"), "xq/0.1")
        self.assertIn("/search?q=from%3Atheo+since%3A2026-10-01&count=10", req.full_url)


try:
    from rich.console import Console
    import xq_tui
except ImportError:  # the agent format needs neither; the rich tests below skip
    Console = xq_tui = None


class Tty(io.StringIO):
    def isatty(self):
        return True


def all_fx():
    return Fake(status=lambda pid: {"status": fx("fx_status_long" if pid == LONG else "fx_status_article")["status"]},
                thread=fx("fx_thread"), search=fx("fx_search"), profile=fx("fx_profile"),
                conversation=fx("fx_conversation"), quotes=fx("fx_search"), statuses=fx("fx_statuses"))


def run_tty(argv, fxc=None, width=100, syn=None):
    """Run a command with a TTY as stdout. Returns (exit code, what the console drew, what reached stdout)."""
    clock = Clock()
    ctx = xq.Ctx(new_store(clock), fxc or all_fx(), syn or Fake(), now=clock)
    out = Tty()
    drawn = Console(record=True, width=width, force_terminal=True, color_system="standard", file=io.StringIO()) if Console else None
    with mock.patch.object(xq_tui, "make_console", lambda f: drawn) if xq_tui else mock.patch.dict(os.environ):
        code = xq.main(argv, ctx, out)
    # read the text back from stdout: rich 15 no longer records what is drawn inside console.capture()
    stdout = out.getvalue()
    return code, re.sub(r"\x1b\[[0-9;]*[A-Za-z]|\x1b\]8;[^\x1b\a]*(?:\x1b\\|\a)", "", stdout) if drawn else "", stdout


class AgentFormatIsUntouched(unittest.TestCase):
    """The one-line format is the product: a pipe, --plain, --json and a missing rich all print it byte for byte."""
    CASES = (["get", LONG], ["thread", "2105734199286345742"], ["search", "x", "-n", "3"], ["user", "theo"],
             ["replies", "2105721434807083061", "-n", "3"], ["get", ART, "--exact"])

    def test_plain_flag_on_a_tty_equals_a_pipe(self):
        for argv in self.CASES:
            _, piped, _ = run(argv, all_fx())
            _, _, tty = run_tty([*argv, "--plain"])
            self.assertEqual(self.no_ms(tty), self.no_ms(piped), argv)
            self.assertNotIn("\x1b", piped, argv)

    def test_a_tty_without_rich_prints_the_plain_format(self):
        for argv in self.CASES:
            _, piped, _ = run(argv, all_fx())
            with mock.patch.dict(sys.modules, {"rich": None, "rich.console": None, "xq_tui": None}):
                out = Tty()
                clock = Clock()
                xq.main(argv, xq.Ctx(new_store(clock), all_fx(), Fake(), now=clock), out)
            self.assertEqual(self.no_ms(out.getvalue()), self.no_ms(piped), argv)

    @staticmethod
    def no_ms(s):  # the footer's ms= is a stopwatch
        return re.sub(r"ms=\d+", "ms=N", s)

    def test_json_on_a_tty_is_json(self):
        _, _, tty = run_tty(["get", LONG, "--json"])
        self.assertEqual(json.loads(tty)["cmd"], "get")


@unittest.skipUnless(xq_tui, "rich is not installed")
class HumanView(unittest.TestCase):
    def test_get_shows_handle_text_nested_quote_media_metrics_and_footer(self):
        code, text, stdout = run_tty(["get", LONG])
        self.assertEqual(code, 0)
        self.assertIn("\x1b[", stdout)  # styled output reached stdout, once
        self.assertEqual(stdout.count("@Av1dlive"), 1)
        for want in ("@Av1dlive", "Jev + GPT-6 Astra just built", "video 24s 1920x1080", "382 likes", "67k views",
                     "@leopardracer", "2,269 words", "ok cmd=get n=1"):
            self.assertIn(want, text)
        self.assertNotIn("↵", text)  # newlines are kept, not folded
        self.assertIn("│ leopardracer", text)  # the quoted post sits indented under its parent

    def test_article_post_names_its_title(self):
        _, text, _ = run_tty(["get", ART])
        self.assertIn('article "How to Build an AI Market Analyst', text)
        self.assertIn("262k views", text)

    def test_thread_is_one_connected_column(self):
        code, text, _ = run_tty(["thread", "2105734199286345742"])
        lines = text.splitlines()
        self.assertEqual(code, 0)
        self.assertEqual(sum(l.startswith("● ") for l in lines), 4)  # one node per post
        first, last = [i for i, l in enumerate(lines) if l.startswith("● ")][::3]
        self.assertTrue(all(l[:1] in ("│", "●") for l in lines[first:last]))  # the rail never breaks between posts
        self.assertIn("2.8k likes", text)
        self.assertIn("374k views", text)
        self.assertIn("claude plugin install next-steps@claude-community", text)
        self.assertIn("ok cmd=thread n=4", text)

    def test_list_commands_render_one_block_per_post(self):
        for argv, handle in ((["search", "x", "-n", "3"], "@AGTPinsights"), (["replies", "2105721434807083061", "-n", "3"], "@ClaudeDevs"),
                             (["posts", "theo", "-n", "3"], "@"), (["quotes", "2105721434807083061"], "@")):
            code, text, _ = run_tty(argv)
            self.assertEqual(code, 0, argv)
            self.assertIn(handle, text)
            self.assertRegex(text.splitlines()[-1], r"^ok cmd=%s n=\d+" % argv[0])

    def test_user_is_a_profile_header(self):
        _, text, _ = run_tty(["user", "theo"])
        for want in ("@theo", "verified", "399k followers", "4.3k following", "joined 2016-10-13", "ok cmd=user"):
            self.assertIn(want, text)

    def test_status_footer_is_coloured_by_status(self):
        console = Console(record=True, width=100, force_terminal=True, file=io.StringIO(), color_system="truecolor")
        for status, colour in (("ok", "32"), ("partial", "33"), ("failed", "31"), ("not_found", "31")):
            console.file = io.StringIO()
            with console.capture() as cap:
                console.print(xq_tui.footer_line(f"# {status} cmd=get", status))
            self.assertIn(colour + "m", cap.get(), status)

    def test_not_found_prints_only_the_footer(self):
        code, text, _ = run_tty(["get", THEO], Fake(status=boom("not_found", "fx", 404)),
                                syn=Fake(tweet=boom("not_found", "syn", 404)))
        self.assertEqual(code, 5)
        self.assertTrue(text.strip().startswith("not_found"), text)

    def test_counts_are_humanised(self):
        self.assertEqual([xq_tui.human_n(n) for n in (None, 0, 999, 1000, 4723, 9999, 10_000, 507_214, 999_999, 4_400_000)],
                         [None, "0", "999", "1k", "4.7k", "10k", "10k", "507k", "1M", "4.4M"])
        self.assertEqual(xq_tui.human_n(4723, exact=True), "4,723")

    def test_it_reads_at_80_columns(self):
        _, text, _ = run_tty(["thread", "2105734199286345742"], width=80)
        self.assertLessEqual(max(len(l) for l in text.splitlines()), 80)
        self.assertIn("ok cmd=thread n=4", text)

    def test_no_color_drops_colour_but_keeps_the_text(self):
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}):
            console = Console(width=100, force_terminal=True, file=io.StringIO())
            with console.capture() as cap:
                console.print(xq_tui.footer_line("# ok cmd=get", "ok"))
        self.assertNotRegex(cap.get(), r"\x1b\[[\d;]*3\dm")  # no foreground colour codes
        self.assertIn("ok cmd=get", re.sub(r"\x1b\[[\d;]*m", "", cap.get()))

    def test_hostile_text_cannot_inject_markup_or_escapes(self):
        r = xq.norm_fx(fx("fx_status_long")["status"], T0)
        r["text"] = "[red]boom[/red] \x1b[31mred\x1b[0m [link=http://evil]x[/link]"
        r = xq.sane(r)
        console = Console(record=True, width=100, force_terminal=True, file=io.StringIO())
        xq_tui.render(xq.Out("get", [r], "get"), lambda _: None, "# ok cmd=get", console)
        text = console.export_text()
        self.assertIn("[red]boom[/red]", text)
        self.assertNotIn("\x1b", text)


if __name__ == "__main__":
    unittest.main()
