<div align="center">

<h1><picture>
  <source media="(prefers-color-scheme: dark) and (max-width: 600px)" srcset="docs/assets/banner-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="docs/assets/banner-mobile.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.svg">
  <img src="docs/assets/banner.svg" alt="xq banner with a compact post card ending in the captured ok status footer" width="1600" style="width:100%;max-width:1600px;height:auto">
</picture></h1>

**A compact, cache-backed X/Twitter reader: a readable view for people, one line per post and a status footer for AI agents.**

<a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue?style=for-the-badge" alt="License MIT"></a>
<img src="https://img.shields.io/badge/Python-3.9%2B-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python 3.9 or newer">
<img src="https://img.shields.io/badge/Tested%20on-Linux-FCC624?style=for-the-badge&logo=linux&logoColor=black" alt="Tested on Linux in CI">
<a href="https://github.com/0xCydral/xq/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/0xCydral/xq/ci.yml?style=for-the-badge&label=CI" alt="CI status"></a>
<img src="https://img.shields.io/badge/Status-alpha-orange?style=for-the-badge" alt="Status: alpha">

</div>

> [!WARNING]
> xq is alpha. It reads public data through third-party upstreams (FxTwitter and the X syndication CDN) that can change or go down without notice. It is not affiliated with X.

**Users:** [What this is](#what-this-is) · [Status](#status) · [How it works](#how-it-works) · [Use it from an AI agent](#use-it-from-an-ai-agent) · [What you need](#what-you-need) · [Install](#install) · [Run it](#run-it) · [Troubleshooting and FAQ](#troubleshooting-and-faq) · [Contributing](#contributing) · [Legal](#legal)

**Developers:** [For developers](#for-developers)

## What this is

xq reads X posts, threads, replies, quotes, profiles and search results from the command line. It has two audiences and prints a different view for each.

- **People** get a readable terminal view, drawn with [rich](https://github.com/Textualize/rich), when the output is a terminal.
- **AI agents** get one compact line per post and a status footer, when the output is piped or `--plain` is set. This is the point of the tool: a post costs few tokens, and the footer says whether the read worked.

Fetched posts are kept in a local SQLite cache, so a repeat read needs no request. You do not need X credentials or API keys for normal reads.

This is the agent format for one post, taken from `fixtures/fx_conversation.json` through the offline test harness, with the text cut at 90 characters:

```text
2105721434807083061 @ClaudeDevs 2026-10-01 18:08 L20.4k R1237 C683 V4.4M +vid | You can now mod Claude Code:↵↵- Change how it behaves↵- Customize the UI↵- Swap in your ow…[+189]
  media: vid 72s 1920x1080
# ok cmd=get n=1 src=fx cache=miss ms=3
```

`L`, `R`, `C` and `V` are likes, reposts, replies and views. `+vid` flags a video. The last line is the status footer.

The repository records one comparison. A baseline agent used its own X-reading tools without xq. A second agent used xq. Both answered 7 tasks (`bench/bench_prompts.md`). The numbers below come from `bench/bench_agg.py`, which prints this table when you run `python3 bench/bench_agg.py`.

| Per task, mean | Baseline tools | xq |
|---|---:|---:|
| Score (fraction of the rubric) | 0.58 | 1.00 |
| Tool calls | 18.9 | 3.3 |
| Time | 513 s | 59 s |
| Tokens above an empty agent | 36.9k | 15.2k |

It is a small sample: 7 baseline runs and 14 xq runs. The rubric the script cites is not in this repository, so the scores are not reproducible from it.

> [!IMPORTANT]
> xq reads public data through third-party services. It posts nothing and logs in to nothing by default. See [Legal](#legal).

<p align="center"><a href="docs/assets/demo.gif"><picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/assets/demo-poster.png">
  <img src="docs/assets/demo.gif" alt="Terminal recording of xq: a post with a video in the human view, a three-post thread drawn as one connected column, then the same post as the one-line text agents read" width="1000">
</picture></a></p>

This is a vhs recording of live runs of xq against public posts, made with `vhs docs/demo.tape` on 2026-11-27. Reads go through xq's normal cache, so a footer can say `cache=hit`. Counts come from X as it was that day.

## Status

Alpha, version 0.1.0. The offline test suite covers the parsing, the cache and the output formats. The upstreams are not under this project's control, so live results can change.

| Command | Source | Fallback | Limits |
|---|---|---|---|
| `get` | FxTwitter v2 | X syndication CDN | The CDN truncates posts over 280 characters and has no article body, views or repost counts |
| `thread` | FxTwitter v2 | None | Follows the author's chain, not every reply |
| `replies` | FxTwitter v2 | None | First 40 replies per page, three pages per command |
| `quotes` | FxTwitter v2 | None | `-n` per page |
| `search` | FxTwitter v2 | Optional logged-in browser | Latest posts only |
| `user`, `posts` | FxTwitter v2 | None | Posts can include reposts; `--original` drops reposts and replies |
| `article` | FxTwitter v2 | None | The CDN has no article body |
| `find`, `show`, `raw` | Local cache | None | No network |

## How it works

<p align="center"><img src="docs/how-it-works.svg" alt="Flow diagram: a command checks the local cache; a hit skips the network and a miss tries FxTwitter, then the X syndication CDN, with an optional logged-in browser for failed searches. Every source becomes one post record, shown as a rich terminal view, a one-line agent format with a status footer, or JSON." width="900"></p>

1. **Check the cache.** xq looks in SQLite first. A fresh entry is returned at once and the footer says `cache=hit`.
2. **Ask the upstreams.** On a miss, xq asks FxTwitter v2. For a single post it then tries the X syndication CDN. Each upstream is paced to one request per second.
3. **Fall back to a browser, if you turned it on.** Only a failed search can use a logged-in browser you control. See [Optional logged-in browser fallback](#optional-logged-in-browser-fallback).
4. **Normalise and store.** Every source becomes one post record, which is saved for the next read.
5. **Print.** A terminal gets the rich view. A pipe, `--plain` or a command without a rich view gets the agent format. `--json` prints one JSON object.

## Use it from an AI agent

Give the agent the `xq` command and tell it to read the footer. The footer is the last line of every response, and it starts with the status:

| Status | Exit code | Meaning |
|---|---:|---|
| `ok` | 0 | The read worked. `n` is the post count, `src` is where it came from (`fx`, `syn`, `session`, `cache`, or a mix) and `cache` is `miss` or `hit age=...`. |
| `partial` | 2 | Some of the data arrived, as in `n=1/2`. `reason` and `hint` say which part failed. |
| `failed` | 3 | Nothing arrived. `reason` is the cause and `tried` lists the upstreams, as in `fx:404,syn:network`. |
| `not_found` | 5 | Nothing matched. For a post, `reason` is `deleted`, `suspended`, `protected` or `unknown`. `show` and `raw` use `not_cached` for a post that is not in the local cache, and `article` uses `no_article` for a post without an article. |
| usage error | 4 | The command line was wrong. The footer reads `# failed reason=usage hint=...`. |

Real footers from the offline test harness:

```text
# partial n=1/2 reason=network:2105721436270993609 cmd=get ms=2 hint=retry the ids that failed with a transient error
# not_found id=2105721434807083061 reason=unknown cmd=get ms=2
```

- **Read the footer, not the silence.** An empty body is not an answer. For a post, `not_found` with `deleted`, `suspended` or `protected` is the only status that says it is gone.
- **`upstream_404_unconfirmed` is a failure, not proof.** FxTwitter answered 404 and nothing confirmed it. Retry in a minute.
- **More results.** A listing footer can carry `more=@cXXXXXX`. Pass that handle to `xq more` for the next page.
- **Retry hints.** `retry=<seconds>` appears when an upstream sent a rate limit with a wait time.
- **Cost.** `--stats` adds `up=<bytes>B req=<requests>` to the footer.
- **Structured output.** `--json` prints `status`, `cmd`, `n`, `src`, `items`, `more` and the footer in one object.

## What you need

| | |
|---|---|
| **Python** | 3.9 or newer. CI runs 3.9 and 3.12. |
| **OS** | Linux. CI runs on Ubuntu only, so macOS and Windows are not covered. |
| **Network** | Internet access to the upstreams. `find`, `show` and `raw` work offline. |
| **Accounts** | None. No X credentials or API keys for normal reads. |
| **Terminal view** | `rich` 13 or newer, installed with the package. From source without rich, xq prints the plain format. |
| **Optional** | The [`agent-browser`](https://agent-browser.dev/) CLI and a browser you control, for the logged-in search fallback. |
| **Disk** | A SQLite cache and a media cache under `~/.local/share/xq` by default. |

## Install

There is no release yet. Install from a source checkout:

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

## Run it

### Read posts

```bash
xq get 2107269392874782873
xq get https://x.com/theo/status/2107269392874782873 --chars 0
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

### Read profiles and search

```bash
xq user theo
xq posts theo -n 20
xq posts theo --original
xq search 'from:theo min_faves:100' -n 20
xq search 'claude code' --top
xq search 'from:theo' --all --max-pages 5
```

Search reads the latest matching posts. `--top` tries engagement thresholds and sorts by likes. `--all` follows cursors up to `--max-pages`.

FxTwitter can return an unconfirmed 404 when its account pool is unavailable. xq reports `upstream_404_unconfirmed`, not `not_found`. Commands that use the pool, such as `thread` and `search`, retry the request after 2 s and 5 s first.

### Use the local cache

Fetched posts, profiles, raw responses, and listing cursors are stored in SQLite. Repeat reads use the cache until their time-to-live expires.

```bash
xq find 'agent browser'
xq show 2107269392874782873
xq raw 2107269392874782873
xq more
xq export theo -n 100
xq media 2107269392874782873 --to ./media
```

`find`, `show`, and `raw` never use the network. `--fresh` bypasses cached data for commands that fetch from an upstream.

| Data | Time-to-live |
|---|---|
| `get`, `thread`, `replies`, `quotes` | 30 minutes |
| `posts` | 15 minutes |
| `search` | 10 minutes |
| A post the syndication CDN truncated | 10 minutes |
| `user` | 24 hours |

### Optional logged-in browser fallback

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

> [!CAUTION]
> Only attach to a browser you control. Remote debugging grants access to browser data and signed-in sessions. Browser operations are paced, capped at 150 per UTC day, and paused for six hours after a login wall or rate limit. The cap and cooldown are stored in `session.db` under `XQ_HOME`.

### Check health

```bash
xq doctor
xq doctor --deep
```

`doctor` checks both upstreams and prints local store statistics. `--deep` reads a fixed set of posts, a thread, search results, and a profile, then writes `canary.json`. Deep checks use `canary.db` and never use browser fallback.

### Options

| Option | Applies to | Effect |
|---|---|---|
| `--json` | every command | One JSON object instead of text |
| `--plain` | every command | Always print the one-line agent format, even on a terminal |
| `--fresh` | every command | Bypass the cache |
| `--chars N` | every command | Cut list text at N characters; `0` keeps all text |
| `--exact` | every command | Print counts as full integers |
| `--stats` | every command | Add upstream bytes and request count to the footer |
| `-n N` | list commands | How many items to return |
| `--sort likes\|recent` | `replies` | Reply order; the default is `likes` |
| `--others` | `replies` | Drop the root author's own replies |
| `--top` | `search` | Add `min_faves` thresholds, up to three pages, sorted by likes |
| `--all`, `--max-pages N` | `search`, `raw`, `export` | `--all` follows cursors on `search`; `--max-pages` caps the pages (default 5). On `raw`, `--all` lists every stored version |
| `--browser-fallback` | `search` | Allow the logged-in browser fallback for this search |
| `--replies`, `--original` | `posts` | Include replies; or drop reposts and replies and keep quotes |
| `--to DIR` | `media` | Also copy the files into `DIR` |
| `--deep` | `doctor` | Run the canary read set now |

### Settings

| Variable | Default | Purpose |
| --- | --- | --- |
| `XQ_HOME` | `~/.local/share/xq` | Directory for the SQLite stores, media cache, canary, and browser lock |
| `XQ_DB` | `$XQ_HOME/xq.db` | Override the main SQLite path |
| `XQ_FX_BASE` | `https://api.fxtwitter.com/2` | Override the FxTwitter base URL, useful for tests |
| `XQ_SESSION_FALLBACK` | unset | Enable browser fallback with `1`, `true`, `yes`, or `on` |
| `XQ_CDP_URL` | unset | Explicit `ws://` or `wss://` browser endpoint |
| `XQ_EDGE_PORT_FILE` | unset | Explicit `DevToolsActivePort` path |
| `XQ_BROWSER_LOCK` | `$XQ_HOME/browser.lock` | Override the browser-operation lock path |

## Troubleshooting and FAQ

> [!TIP]
> When a read fails, copy the footer line. It names the status, the reason and the upstreams that were tried, and the [wrong output form](https://github.com/0xCydral/xq/issues/new?template=wrong-output.yml) asks for it.

<details>
<summary><b>The footer says <code>failed</code> with a 503, a timeout or a rate limit.</b></summary>

An upstream is down or is limiting you. xq retries 5xx errors and timeouts, waiting 1 s and then 2 s, and it waits out a `Retry-After` of up to 5 s. A longer wait, or a 429 with no `Retry-After`, ends the read with `reason=rate_limited`, plus `retry=<seconds>` when the upstream gave a wait time. Wait that long, or a minute for other errors, then run the command again. `xq doctor` shows which upstream answers.

</details>

<details>
<summary><b>What is the difference between <code>not_found</code> and <code>upstream_404_unconfirmed</code>?</b></summary>

`not_found` (exit 5) means nothing matched. For a post, an upstream confirmed it: the syndication CDN reported it missing, or FxTwitter said it is protected. The `reason` is `deleted`, `suspended`, `protected` or `unknown`. `show` and `raw` also use `not_cached`, and `article` uses `no_article`.

A 404 from FxTwitter alone is not proof, because its account pool answers 404 for live objects now and then. When the syndication CDN cannot confirm it, xq reports `upstream_404_unconfirmed` as a failure (exit 3). Try again in a minute before you treat the post as deleted.

</details>

<details>
<summary><b>I see old counts or an old version of a post.</b></summary>

The cache serves a read until its time-to-live ends (see the table under [Use the local cache](#use-the-local-cache)). The footer shows `cache=hit age=...`. Add `--fresh` to bypass the cache and ask an upstream again.

</details>

<details>
<summary><b>Why does <code>search</code> fail while <code>get</code> works?</b></summary>

Single-post reads use FxTwitter's keyless status endpoint and have the syndication CDN as a second route. Search, profiles, threads and replies go through FxTwitter's pool of X accounts, which has no second route. When that pool is down, search fails and `get` still works. With the [browser fallback](#optional-logged-in-browser-fallback) on, a failed search can use your logged-in browser. In that mode, two FxTwitter search failures in a row make xq skip FxTwitter search for 10 minutes. `--no-breaker` ignores that pause.

</details>

<details>
<summary><b>The output has no colours or panels.</b></summary>

The rich view only runs when standard output is a terminal, the command is one of `get`, `thread`, `replies`, `quotes`, `search`, `posts`, `user` or `more`, and rich is installed. In a pipe or a redirect you get the plain format. Pass `--plain` to get it in a terminal. Set `NO_COLOR` to turn colours off in the rich view, which rich reads itself. For scripts, use `--json`.

</details>

<details>
<summary><b>The browser fallback does nothing.</b></summary>

It needs the `agent-browser` CLI, and either `--browser-fallback` or `XQ_SESSION_FALLBACK=1`, and an explicit `XQ_CDP_URL` or `XQ_EDGE_PORT_FILE`. Run `xq doctor` with the fallback enabled. The `session` row says whether the browser is connected, whether a cooldown is active, and how many of the 150 daily operations are used.

</details>

<details>
<summary><b>What leaves my machine?</b></summary>

The ids, handles and queries you read. They go to `api.fxtwitter.com` and `cdn.syndication.twimg.com`, with the user agent `xq/0.1`. `xq media` downloads files from X's media CDN. With the browser fallback on, the search runs in your own browser against X. `XQ_FX_BASE` points xq at a different FxTwitter-compatible server.

</details>

<details>
<summary><b>Can xq post, like or log in?</b></summary>

No. It only reads. It needs no credentials. The optional browser fallback uses a session that you already have open.

</details>

## Contributing

The most useful help is a report of output you think is wrong. Use the [wrong output form](https://github.com/0xCydral/xq/issues/new?template=wrong-output.yml) for that and the [bug report form](https://github.com/0xCydral/xq/issues/new?template=bug-report.yml) for crashes.

For code changes, read [CONTRIBUTING.md](CONTRIBUTING.md). In short: keep a pull request to one change, add or update a test, run `python test_xq.py`, and use Conventional Commits.

## Legal

xq is not affiliated with, endorsed by or sponsored by X Corp. It reads public data through third-party upstreams, FxTwitter and the X syndication CDN, and through X's media CDN for `xq media`. Posts and media belong to their authors. Respect X's terms of service and the terms of those upstreams. Nothing is posted, liked or changed on any account.

xq is licensed under the MIT license. See [LICENSE](LICENSE).

---

## For developers

Everything below is reference material: the layout, the cache and network behavior, the tests and the known limits. Users do not need it.

### Repository layout

| Path | What it holds |
|---|---|
| `xq.py` | The reader: upstream clients, the SQLite store, command handlers, the footer and the command line. It uses only the standard library. |
| `xq_tui.py` | The rich terminal view, loaded only on a terminal. |
| `xq` | The source launcher. It runs `xq.py` from its own folder. |
| `test_xq.py`, `fixtures/` | The offline test suite and the recorded upstream responses it uses. |
| `bench/` | Benchmark prompts, ground-truth collection and result aggregation. |
| `docs/` | The banners and demo in `docs/assets/`, the demo's `demo.tape`, and `how-it-works.svg`. |
| `pyproject.toml` | Packaging. The `xq` console command points at `xq:main`; the one dependency is `rich>=13`. |
| `.github/` | The CI workflow, issue forms and the pull request template. |

### Cache and network behavior

- Requests send the user agent `xq/0.1`. The default timeout is 15 s.
- Each upstream is paced to one request per second. The pacing is kept in the SQLite store, so separate xq processes share it.
- A 429 with a `Retry-After` of up to 5 s is waited out. A longer one, or none, raises `rate_limited`.
- A timeout, a network error or a 5xx is retried up to three attempts in total, waiting 1 s and then 2 s.
- FxTwitter calls that use its account pool and answer 404 are retried after 2 s and 5 s. The third 404 becomes `upstream_404_unconfirmed`.
- A single-post read uses FxTwitter's status endpoint, which is not retried on a 404, and then tries the syndication CDN. A post is called gone only when the CDN reports it missing or FxTwitter reports it protected. Otherwise a 404 becomes `upstream_404_unconfirmed`.
- The browser fallback is capped at 150 operations per UTC day and paused for six hours after a login wall or rate limit. With the fallback on, two FxTwitter search failures in a row make search skip FxTwitter for 10 minutes.

### Settings for development

| Variable | Default | Purpose |
| --- | --- | --- |
| `XQ_TRACE` | unset | Append one `epoch backend url` line per upstream request to this file, as a benchmark aid |

The user-facing settings are in [Settings](#settings).

### Tests

The test suite is offline and needs no third-party packages:

```bash
python3 test_xq.py
python3 xq.py --selftest
```

[CI](.github/workflows/ci.yml) runs `python test_xq.py` on Ubuntu 24.04 with Python 3.9 and 3.12, installs the package and checks `xq --help`. It then uninstalls rich and runs the suite again, so the plain path stays covered.

### Benchmarks

The `bench/` directory contains the benchmark prompts (`bench_prompts.md`), ground-truth collection from FxTwitter v2 (`gt.mjs`), a probe of FxTwitter endpoint reliability (`flaky.mjs`) and result aggregation (`bench_agg.py`). Collection needs Node.js and network access. Normal tests do not.

### Rebuilding the demo

The demo needs [vhs](https://github.com/charmbracelet/vhs). Run this from the repository root:

```bash
vhs docs/demo.tape
```

`vhs` writes `docs/assets/demo.gif` and `docs/assets/demo-poster.png` from live reads, so the posts and counts change with X.

### Upstreams and limits

- FxTwitter v2 is the primary keyless API. Its availability and results can change.
- The X syndication CDN is a fallback for single posts. It can truncate long posts and does not provide article bodies, views, or repost counts.
- Thread reads follow the author's chain, not every reply.
- Reply reads are limited to the first 40 replies per page and three pages per command.
- Profile post reads can include reposts. `--original` removes reposts and replies.
- Media downloads come from X's media CDN and respect the requested post's available files.

### Credits and licenses

xq is MIT licensed. See [LICENSE](LICENSE). The reader uses the Python standard library. `rich` draws the terminal view, and packaging uses `setuptools`.
