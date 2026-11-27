"""The human view of xq: the same records as the one-line format, drawn with rich.

xq.py imports this module only when stdout is a TTY, `--plain` is absent and rich imports.
Agents, pipes, CI and the tests never depend on it. Colour carries meaning, nothing else:
cyan = who and where (handles, links, the thread rail), green / yellow / red = the status
footer, dim = everything that is metadata.
"""
from rich.console import Console, Group
from rich.constrain import Constrain
from rich.panel import Panel
from rich.segment import Segment
from rich import box
from rich.text import Text

MAX_WIDTH = 100  # a wider terminal does not get longer lines: prose reads worse past this
QUOTE_CHARS = 420  # a quoted post is context, so it is cut here; `xq get <id>` shows it whole
STATUS = {"ok": "green", "partial": "yellow", "failed": "red", "not_found": "red"}
URL = r"https?://[^\s]+"
HANDLE = r"(?<![\w@])@\w{1,15}"


def make_console(file):
    """A console on `file`. Rich reads NO_COLOR and the terminal width on its own."""
    return Console(file=file)


def human_n(n, exact=False):
    """4723 -> 4.7k, 507214 -> 507k, 4_400_000 -> 4.4M. None -> None."""
    if n is None:
        return None
    if exact:
        return f"{n:,}"
    if n < 1000:
        return str(n)
    for div, suf in ((1e3, "k"), (1e6, "M"), (1e9, "B")):
        v = n / div
        s = f"{v:.1f}" if v < 10 else f"{v:.0f}"
        if float(s) < 1000 or suf == "B":
            return (s[:-2] if s.endswith(".0") else s) + suf
    return str(n)


def when(iso):
    return (iso or "?").replace("T", " ")[:16]


class Gutter:
    """Draw a renderable with a fixed left gutter on every line; the first line may use another one."""

    def __init__(self, renderable, first, rest, first_style="dim", rest_style="dim"):
        self.renderable, self.first, self.rest = renderable, first, rest
        self.first_style, self.rest_style = first_style, rest_style

    def __rich_console__(self, console, options):
        width = max(len(self.first), len(self.rest))
        inner = options.update_width(max(1, options.max_width - width))
        for i, line in enumerate(console.render_lines(self.renderable, inner, pad=False)):
            mark, style = (self.first, self.first_style) if i == 0 else (self.rest, self.rest_style)
            yield Segment(mark.ljust(width), console.get_style(style))
            yield from line
            yield Segment.line()


def body_text(text, chars=0):
    """Post text with its newlines kept, links and @handles styled. `chars` cuts like the one-line format."""
    t = (text or "").replace("\r\n", "\n")
    cut = chars and len(t) > chars
    out = Text(t[:chars].rstrip() if cut else t, overflow="fold")
    out.highlight_regex(URL, "cyan underline")
    out.highlight_regex(HANDLE, "cyan")
    if cut:
        out.append(f" …[+{len(t) - chars}]", style="dim")
    return out


def media_line(m):
    size = f"{m['width']}x{m['height']}" if m.get("width") else ""
    kind = m["type"]
    if kind == "video":
        bits = ["video", f"{int(round(m['duration']))}s" if m.get("duration") else "", size]
    else:
        bits = [{"gif": "gif", "photo": "photo", "external": "external media"}.get(kind, kind), size]
    return [b for b in bits if b]


def media_badges(media):
    """One dim line: 'video 24s 3310x2532', or '3 photos' when photos only."""
    photos = [m for m in media if m["type"] == "photo"]
    others = [m for m in media if m["type"] != "photo"]
    parts = [" ".join(media_line(m)) for m in others]
    if photos:
        sizes = {f"{m['width']}x{m['height']}" for m in photos if m.get("width")}
        parts.append(f"{len(photos)} photo{'s' * (len(photos) > 1)}" + (f" {sizes.pop()}" if len(sizes) == 1 else ""))
    if not parts:
        return None
    return Text("  ".join(f"[{p}]" for p in parts), style="dim")


def header(r):
    t = Text()
    t.append(r["name"] or r["handle"] or "?", style="bold")
    t.append(f"  @{r['handle']}" if r["handle"] else "", style="cyan")
    t.append("  " + when(r["created_at"]), style="dim")
    return t


def metrics(r, exact=False):
    """A dim row: 4.7k likes  93 reposts  265 replies  507k views. Counts the source lacks are left out."""
    bits = []
    for key, label in (("likes", "likes"), ("reposts", "reposts"), ("replies", "replies"),
                       ("quotes", "quotes"), ("views", "views")):
        v = human_n(r.get(key), exact)
        if v is not None:
            bits.append(f"{v} {label[:-1] if v == '1' else label}")
    return Text("   ".join(bits), style="dim") if bits else None


def post_block(r, lookup, chars=0, exact=False, nested=False):
    parts = [header(r)]
    if r.get("reposted_by"):
        parts.append(Text(f"reposted by @{r['reposted_by']}", style="dim"))
    if r.get("reply_to_handle") and r["reply_to_handle"].lower() != (r["handle"] or "").lower():  # a self-reply is a thread, not news
        parts.append(Text(f"replying to @{r['reply_to_handle']}", style="dim"))
    if r.get("text"):
        parts.append(body_text(r["text"], chars))
    if r.get("truncated"):
        parts.append(Text("text cut upstream; try `xq get --fresh` for the full post", style="dim"))
    badges = media_badges(r.get("media") or [])
    if badges:
        parts.append(badges)
    art = r.get("article")
    if art:
        line = Text(f'article "{art["title"]}"', style="bold")
        if art.get("words"):
            line.append(f"  {art['words']:,} words", style="dim")
        line.append(f"  xq article {r['id']}", style="dim")
        parts.append(line)
    if r.get("community_note"):
        parts.append(Text("note: " + r["community_note"], style="dim"))
    if r.get("quote_id") and not nested:
        q = lookup(r["quote_id"]) if lookup else None
        inner = post_block(q, lookup, QUOTE_CHARS, exact, nested=True) if q else Text(f"quoted post {r['quote_id']} (not cached)", style="dim")
        parts.append(Gutter(inner, "│ ", "│ "))
    if not nested:
        m = metrics(r, exact)
        if m:
            parts += [Text(""), m] if parts and len(parts) > 1 else [m]
    return Group(*parts)


def thread_column(items, lookup, chars, exact):
    """The posts of one thread joined by a vertical rail: a node on each header, a rail between posts."""
    out = []
    for i, r in enumerate(items):
        last = i == len(items) - 1
        out.append(Gutter(post_block(r, lookup, chars, exact), "● ", "  " if last else "│ ", "cyan", "dim"))
        if not last:
            out.append(Gutter(Text(""), "│ ", "│ "))
    return Group(*out)


def profile(u, exact=False):
    head = Text()
    head.append(u.get("name") or u["handle"], style="bold")
    head.append(f"  @{u['handle']}", style="cyan")
    if u.get("verified"):
        head.append("  verified", style="dim")
    if u.get("protected"):
        head.append("  protected", style="yellow")
    rows = [head]
    if u.get("bio"):
        rows.append(body_text(u["bio"]))
    where = [b for b in (u.get("location"), u.get("website"), f"joined {(u.get('joined') or '?')[:10]}") if b]
    rows.append(Text("  ·  ".join(where), style="dim"))
    counts = [f"{human_n(u[k], exact)} {label}" for k, label in
              (("followers", "followers"), ("following", "following"), ("posts", "posts")) if u.get(k) is not None]
    if counts:
        rows.append(Text("   ".join(counts)))
    return Panel(Group(*rows), box=box.ROUNDED, border_style="dim", padding=(0, 1))


def footer_line(footer, status):
    """'# ok cmd=get n=1 ...' -> the status word coloured, the rest dim."""
    body = footer[2:] if footer.startswith("# ") else footer
    word, _, rest = body.partition(" ")
    line = Text()
    line.append(word, style="bold " + STATUS.get(status, "default"))
    line.append(" " + rest if rest else "", style="dim")
    return line


def render(o, lookup, footer, console, chars=0, exact=False):
    """Print one command result for a person. `o` is xq's Out; `lookup(id)` finds a stored quoted post."""
    parts = []
    if o.cmd == "user" and o.items:
        parts.append(profile(o.items[0], exact))
    elif o.cmd == "thread":
        parts.append(thread_column(o.items, lookup, chars, exact))
    else:
        for i, r in enumerate(o.items):
            parts += [Text("")] * (i > 0) + [post_block(r, lookup, chars, exact)]
    hint = o.hint or (not o.items and o.empty_hint)
    if o.status == "ok" and hint:
        parts += [Text("")] * bool(parts) + [Text("hint: " + hint, style="dim italic")]
    parts += [Text("")] * bool(parts) + [footer_line(footer, o.status)]
    console.print(Constrain(Group(*parts), min(console.width, MAX_WIDTH)))
