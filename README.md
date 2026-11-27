# xq

xq is a compact, cache-backed X/Twitter reader for people and AI agents. It returns one line per post plus a status footer, so an agent can read more posts with fewer tokens.

The runtime uses only the Python standard library. No X credentials or API keys are required for normal reads.

[![Animated card showing the real output of xq get on one public post: its metadata, text, quoted post, an 11-second 2278x1762 video, and the ok status footer](docs/assets/demo.gif)](docs/assets/demo.gif)

The animation replays the real output of `python3 xq.py get 2107615261893464226 --stats --fresh`, captured on 2026-11-25. Posts, counts and timings come from X as it was that day, so live results can change. The GIF is drawn from the recorded stdout in `scripts/demo_transcript.json` and runs no xq code; rebuild it with `python3 scripts/render_demo.py`.

<details>
<summary>Text equivalent</summary>

Exact stdout of the captured run (exit code 0, empty stderr):

```text
2107615261893464226 @theo 2026-10-06 23:33 L2725 R44 C141 V155k +vid q:2107269392874782873 | Holy shit this is incredible for in-app mocks of UI changes. Opus 5.5 just made real mocks for 5 different treatments and rendered them in-thread 🤯
  > q 2107269392874782873 @theo: We just shipped in-app visualization capabilities in T3 Code. This enables agents to build cool dynamic experiences within the thread.↵↵Huge shoutout to @davis7 for pushing us on this (and building most of it). Didn't expect to dig it so much.
  media: vid 11s 2278x1762
# ok cmd=get n=1 src=fx cache=miss ms=332 up=10120B req=1
```

</details>

## Install

Requires Python 3.9 or newer.

```bash
python -m pip install .
xq --help
```

To run directly from a source checkout:

```bash
python3 xq.py --help
./xq --help
```

The source launcher finds `xq.py` beside itself. The installed package provides the same `xq` command through a console entry point.

## Read posts

```bash
xq get 2107615261893464226
xq get https://x.com/theo/status/2107615261893464226 --chars 0
xq thread 2105734199286345742
xq replies 2105721434807083061 -n 20 --sort likes
xq quotes 2105721434807083061 -n 20
xq article 2101982527871131955
```

`get` prints full post text. List commands cut text at 280 characters by default. Use `--chars 0` to keep all text, `--exact` to print full counts, or `--json` for one JSON object.

Every response ends with a machine-readable footer:

```text
# ok cmd=get n=1 src=fx cache=miss ms=842
```

Exit codes are `0` for success, `2` for partial results, `3` for failure, `4` for invalid usage, and `5` for a missing or protected post.

## Read profiles and search

```bash
xq user theo
xq posts theo -n 20
xq posts theo --original
xq search 'from:theo min_faves:100' -n 20
xq search 'claude code' --top
xq search 'from:theo' --all --max-pages 5
```

Search reads the latest matching posts. `--top` tries engagement thresholds and sorts by likes. `--all` follows cursors up to `--max-pages`.

FxTwitter can return an unconfirmed 404 when its account pool is unavailable. xq reports `upstream_404_unconfirmed`, not `not_found`, and retries that request.

## Use the local cache

Fetched posts, profiles, raw responses, and listing cursors are stored in SQLite. Repeat reads use the cache until their time-to-live expires.

```bash
xq find 'agent browser'
xq show 2107615261893464226
xq raw 2107615261893464226
xq more
xq export theo -n 100
xq media 2107615261893464226 --to ./media
```

`find`, `show`, and `raw` never use the network. `--fresh` bypasses cached data for commands that fetch from an upstream.

## Optional logged-in browser fallback

Browser fallback is disabled by default. When enabled, a failed search can read results from a logged-in X session in an existing browser. xq attaches through the Chrome DevTools Protocol (CDP), opens a private tab, and closes it afterward. It never starts a browser or a background service.

Install the separate [`agent-browser`](https://agent-browser.dev/) CLI, then provide an explicit CDP endpoint:

```bash
xq search 'from:theo' --browser-fallback
```

Or enable it for the process:

```bash
XQ_SESSION_FALLBACK=1 xq search 'from:theo'
```

Set `XQ_CDP_URL` to the browser's WebSocket URL:

```bash
XQ_CDP_URL='ws://127.0.0.1:9222/devtools/browser/your-session-id' \
  xq search 'from:theo' --browser-fallback
```

Alternatively, set `XQ_EDGE_PORT_FILE` to a `DevToolsActivePort` file containing a port and browser WebSocket path. There is no implicit browser path.

Only attach to a browser you control. Remote debugging grants access to browser data and signed-in sessions. Browser operations are paced, capped at 150 per UTC day, and paused for six hours after a login wall or rate limit. The cap and cooldown are stored in `session.db` under `XQ_HOME`.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `XQ_HOME` | `~/.local/share/xq` | Directory for the SQLite stores, media cache, canary, and browser lock |
| `XQ_DB` | `$XQ_HOME/xq.db` | Override the main SQLite path |
| `XQ_FX_BASE` | `https://api.fxtwitter.com/2` | Override the FxTwitter base URL, useful for tests |
| `XQ_SESSION_FALLBACK` | unset | Enable browser fallback with `1`, `true`, `yes`, or `on` |
| `XQ_CDP_URL` | unset | Explicit `ws://` or `wss://` browser endpoint |
| `XQ_EDGE_PORT_FILE` | unset | Explicit `DevToolsActivePort` path |
| `XQ_BROWSER_LOCK` | `$XQ_HOME/browser.lock` | Override the browser-operation lock path |

## Check health

```bash
xq doctor
xq doctor --deep
```

`doctor` checks both upstreams and prints local store statistics. `--deep` reads a fixed set of posts, a thread, search results, and a profile, then writes `canary.json`. Deep checks use `canary.db` and never use browser fallback.

## Tests and benchmarks

The test suite is offline and needs no third-party packages:

```bash
python3 test_xq.py
python3 xq.py --selftest
```

The `fixtures/` directory holds recorded upstream responses. The `bench/` directory contains benchmark prompts, ground-truth collection, and result aggregation. Benchmark collection requires Node.js and network access; normal tests do not.

## Upstreams and limits

- FxTwitter v2 is the primary keyless API. Its availability and results can change.
- The X syndication CDN is a fallback for single posts. It can truncate long posts and does not provide article bodies, views, or repost counts.
- Thread reads follow the author's chain, not every reply.
- Reply reads are limited to the first 40 replies per page and three pages per command.
- Profile post reads can include reposts. `--original` removes reposts and replies.
- Media downloads come from X's media CDN and respect the requested post's available files.

This project is not affiliated with X.

## License

MIT. See [LICENSE](LICENSE).
