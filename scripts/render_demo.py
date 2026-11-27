#!/usr/bin/env python3
"""Render docs/assets/demo.gif from the recorded real output in demo_transcript.json.

The renderer runs no xq code and makes no network or model call. It only draws
the stdout already stored in the transcript.

    python3 scripts/render_demo.py          # rebuild docs/assets/demo.gif
    python3 scripts/render_demo.py --check  # decode, verify, and compare to a fresh render

Needs Pillow. Byte-for-byte reproducibility holds for the same Pillow version and
the same installed fonts (the fonts in use are printed).
"""
import argparse
import io
import json
import re
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
TRANSCRIPT = ROOT / "scripts" / "demo_transcript.json"
GIF = ROOT / "docs" / "assets" / "demo.gif"
POSTER = ROOT / "docs" / "assets" / "demo-poster.png"
README = ROOT / "README.md"

W, H = 1000, 640
STEP_MS = 40          # animation frame interval
HOLD_MS = 3000        # final frame hold
ANIM_END = 7.5        # seconds until the final state is reached
MAX_BYTES = 3 * 1024 * 1024

# depager "Crimson Black": black ground, white ink, crimson only for the live/read state.
BG = (0, 0, 0)
CARD = (10, 10, 10)
LINE = (38, 38, 38)
INK = (255, 255, 255)
MUTED = (140, 140, 140)
DIM = (96, 96, 96)
CRIMSON = (220, 20, 60)

SANS = ["/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
SANS_BOLD = ["/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
             "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
MONO = ["/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/hack/Hack-Regular.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf"]
SANS_FALLBACK = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
EMOJI = ["/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf"]

FONTS_USED = []


def load(paths, size, **kw):
    for p in paths:
        if Path(p).exists():
            if p not in FONTS_USED:
                FONTS_USED.append(p)
            return ImageFont.truetype(p, size, **kw)
    return ImageFont.load_default(size)  # deterministic Pillow built-in fallback


F_POST = load(SANS, 32)
F_QUOTE = load(SANS, 20)
F_HEAD = load(MONO, 16)
F_SMALL = load(MONO, 14)
F_CHIP = load(MONO, 16)
F_STATE = load(SANS_BOLD, 14)
F_EMOJI = load(EMOJI, 109) if Path(EMOJI[0]).exists() else None

PAD = 36
CARD_BOX = (24, 56, W - 24, H - 24)
TEXT_X = CARD_BOX[0] + PAD
TEXT_W = CARD_BOX[2] - CARD_BOX[0] - 2 * PAD


# ---- transcript -----------------------------------------------------------

def load_transcript():
    t = json.loads(TRANSCRIPT.read_text(encoding="utf-8"))
    for key in ("schema_version", "captured_at", "command", "exit_code", "stdout",
                "stderr", "network", "provenance", "rebuild_command"):
        assert key in t, f"transcript missing {key}"
    return t


def parse(stdout):
    """Split the real stdout into the fields the card draws. Fails loudly on a shape change."""
    lines = stdout.rstrip("\n").split("\n")
    assert len(lines) in (3, 4), f"expected 3 or 4 stdout lines, got {len(lines)}"
    m = re.match(r"^(\d+) (@\w+) (\d{4}-\d\d-\d\d \d\d:\d\d) (L\S+ R\S+ C\S+ V\S+) (\+\S+)(?: q:(\d+))? \| (.*)$", lines[0])
    assert m, "post line has an unexpected shape"
    pid, handle, ts, counts, flag, qid, body = m.groups()
    quote_head, quote = "", ""
    if len(lines) == 4:
        q = re.match(r"^  > q (\d+) (@\w+): (.*)$", lines[1])
        assert q, "quote line has an unexpected shape"
        quote_head, quote = f"q {q.group(1)}  {q.group(2)}", q.group(3)
        assert qid == q.group(1), "quoted post id differs between the post and quote lines"
    media = re.match(r"^  media: (.*)$", lines[-2])
    assert media, "media line has an unexpected shape"
    assert lines[-1].startswith("# ok "), "footer is not an ok footer"
    # Two beats: the post splits at its sentence boundary, verbatim.
    first, sep, second = body.partition(". ")
    assert sep, "post body has no sentence boundary"
    beats = [first + ".", second]
    assert " ".join(beats) == body
    return {"meta": f"{pid}  {handle}  {ts}  {counts}", "beats": beats, "flag": flag,
            "quote_head": quote_head, "quote": quote,
            "media": media.group(1), "footer": lines[-1]}


# ---- drawing --------------------------------------------------------------

def is_emoji(ch):
    return ord(ch) >= 0x1F000


_FALLBACK = {}


def face(ch, font):
    """Noto Sans has no U+21B5 (the real quote text uses it), so draw it from DejaVu Sans."""
    if ch != "↵":
        return font
    if font.size not in _FALLBACK:
        _FALLBACK[font.size] = load(SANS_FALLBACK, font.size)
    return _FALLBACK[font.size]


def text_len(s, font):
    total = 0.0
    for ch in s:
        total += font.size * 1.15 if is_emoji(ch) else face(ch, font).getlength(ch)
    return total


def wrap(text, font, width):
    lines, cur = [], ""
    for word in text.split(" "):
        trial = word if not cur else cur + " " + word
        if cur and text_len(trial, font) > width:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    lines.append(cur)
    return lines


def draw_text(img, xy, s, font, fill):
    d = ImageDraw.Draw(img)
    x, y = xy
    run = ""
    for ch in s + "\0":
        if ch != "\0" and not is_emoji(ch) and face(ch, font) is font:
            run += ch
            continue
        if run:
            d.text((x, y), run, font=font, fill=fill)
            x += font.getlength(run)
            run = ""
        if ch != "\0" and not is_emoji(ch):
            alt = face(ch, font)
            d.text((x, y), ch, font=alt, fill=fill)
            x += alt.getlength(ch)
        elif ch != "\0":
            size = int(font.size * 1.1)
            if F_EMOJI is not None:
                tile = Image.new("RGBA", (136, 128), (0, 0, 0, 0))
                ImageDraw.Draw(tile).text((0, 0), ch, font=F_EMOJI, embedded_color=True)
                tile = tile.crop(tile.getbbox()).resize((size, size), Image.LANCZOS)
                img.paste(tile, (int(x), int(y + font.size * 0.12)), tile)
            x += font.size * 1.15


def reveal(lines, n):
    """Yield (line, visible_text) for the first n characters across wrapped lines."""
    out = []
    for line in lines:
        out.append(line[:max(n, 0)])
        n -= len(line) + 1
    return out


def prog(t, start, dur):
    return min(max((t - start) / dur, 0.0), 1.0)


# Timeline in seconds: (start, duration) per element.
T = {"meta": (0.3, 0.8), "b1": (1.2, 1.2), "b2": (2.5, 1.7), "qhead": (4.4, 0.2),
     "qtext": (4.7, 1.2), "chip": (6.1, 0.2), "footer": (6.4, 1.0)}


def frame(p, t):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.text((CARD_BOX[0], 28), "$ " + p["command"], font=F_SMALL, fill=DIM, anchor="lm")
    d.rounded_rectangle(CARD_BOX, 14, fill=CARD, outline=LINE)

    # state: crimson live dot (blinks while reading), steady READ at the end
    done = t >= ANIM_END
    label = "READ" if done else "LIVE"
    sx = CARD_BOX[2] - PAD
    d.text((sx, 94), label, font=F_STATE, fill=CRIMSON, anchor="rm")
    lw = F_STATE.getlength(label)
    if done or int(t * 1000 / 400) % 2 == 0:
        cx, cy = sx - lw - 14, 94
        d.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), fill=CRIMSON)

    # metadata row
    n = int(len(p["meta"]) * prog(t, *T["meta"]))
    d.text((TEXT_X, 94), p["meta"][:n], font=F_HEAD, fill=MUTED, anchor="lm")
    d.line((TEXT_X, 122, CARD_BOX[2] - PAD, 122), fill=LINE)

    # post text, two beats
    y = 146
    for key, beat in zip(("b1", "b2"), p["beats"]):
        lines = wrap(beat, F_POST, TEXT_W)
        n = int((len(beat) + 1) * prog(t, *T[key]))
        for line, shown in zip(lines, reveal(lines, n)):
            if shown:
                draw_text(img, (TEXT_X, y), shown, F_POST, INK)
            y += 44

    # quoted post, nested card, when the captured post includes one
    qx0, qx1 = TEXT_X, CARD_BOX[2] - PAD
    qy1 = y
    if p["quote"]:
        qy0 = y + 12
        qlines = wrap(p["quote"], F_QUOTE, qx1 - qx0 - 40)
        qy1 = qy0 + 62 + 30 * len(qlines)
        assert qy1 + 60 < 582, "quoted post leaves no room for media and footer"
        if t >= T["qhead"][0]:
            d.rounded_rectangle((qx0, qy0, qx1, qy1), 10, fill=BG, outline=LINE)
            n = int(len(p["quote_head"]) * prog(t, *T["qhead"]))
            d.text((qx0 + 20, qy0 + 26), p["quote_head"][:n], font=F_SMALL, fill=MUTED, anchor="lm")
            n = int((len(p["quote"]) + 1) * prog(t, *T["qtext"]))
            qy = qy0 + 48
            for shown in reveal(qlines, n):
                if shown:
                    draw_text(img, (qx0 + 20, qy), shown, F_QUOTE, INK)
                qy += 30

    # media chip
    cy0 = qy1 + 26
    assert cy0 + 34 < 582, "post leaves no room for media and footer"
    if t >= T["chip"][0]:
        chip = p["media"]
        cw = F_CHIP.getlength(chip) + 32
        d.rounded_rectangle((TEXT_X, cy0, TEXT_X + cw, cy0 + 34), 17, outline=MUTED)
        d.text((TEXT_X + 16, cy0 + 17), chip, font=F_CHIP, fill=INK, anchor="lm")
        d.text((TEXT_X + cw + 14, cy0 + 17), "media", font=F_SMALL, fill=DIM, anchor="lm")

    # real footer, typed last
    n = int(len(p["footer"]) * prog(t, *T["footer"]))
    d.text((TEXT_X, 582), p["footer"][:n], font=F_SMALL, fill=MUTED, anchor="lm")
    return img


def render_bytes(transcript):
    p = parse(transcript["stdout"])
    p["command"] = transcript["command"]
    times = [i * STEP_MS / 1000 for i in range(int(ANIM_END * 1000 / STEP_MS))]
    frames = [frame(p, t) for t in times] + [frame(p, ANIM_END)]
    durations = [STEP_MS] * len(times) + [HOLD_MS]
    pal = frames[-1].quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    pframes = [f.quantize(palette=pal, dither=Image.Dither.NONE) for f in frames]
    buf = io.BytesIO()
    pframes[0].save(buf, format="GIF", save_all=True, append_images=pframes[1:],
                    duration=durations, loop=0, optimize=False, disposal=1)
    return buf.getvalue()


# ---- check ----------------------------------------------------------------

def write_poster():
    with Image.open(GIF) as gif:
        gif.seek(gif.n_frames - 1)
        gif.convert("RGB").save(POSTER, optimize=True)


def check_poster(data):
    if not POSTER.exists():
        raise AssertionError("docs/assets/demo-poster.png is missing; run python3 scripts/render_demo.py")
    with Image.open(io.BytesIO(data)) as gif, Image.open(POSTER) as poster:
        gif.seek(gif.n_frames - 1)
        if poster.convert("RGB").tobytes() != gif.convert("RGB").tobytes():
            raise AssertionError("demo-poster.png differs from the GIF's final frame")


def check():
    t = load_transcript()
    assert t["exit_code"] == 0 and t["stderr"] == "", "recorded run was not clean"
    data = GIF.read_bytes()
    assert len(data) < MAX_BYTES, f"GIF is {len(data)} bytes, limit {MAX_BYTES}"
    im = Image.open(io.BytesIO(data))
    assert im.size == (W, H), f"size {im.size}"
    total, last, n = 0, 0, 0
    for i in range(im.n_frames):
        im.seek(i)
        im.convert("RGB").load()  # full decode of every frame
        last = im.info.get("duration", 0)
        total += last
        n += 1
    assert n == im.n_frames and n > 1, "frame count mismatch"
    assert last >= 2500, f"final hold {last} ms is under 2500"
    assert 9000 <= total <= 11000, f"duration {total} ms is outside 9-11 s"
    assert render_bytes(t) == data, "GIF is stale; run python3 scripts/render_demo.py"
    check_poster(data)
    readme = README.read_text(encoding="utf-8")
    assert 'srcset="docs/assets/demo-poster.png"' in readme, "README lacks the reduced-motion poster"
    assert 'src="docs/assets/demo.gif" alt=' in readme and 'width="1000"' in readme, "README GIF needs alt text and explicit width"
    print(f"frames={n} size={W}x{H} bytes={len(data)} duration={total}ms final_hold={last}ms")
    print("fonts: " + ", ".join(FONTS_USED))
    print("poster: final GIF frame; README width and reduced-motion source present")
    print("RESULT pass")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="verify the committed GIF without writing")
    a = ap.parse_args()
    if a.check:
        try:
            check()
        except AssertionError as e:
            print(f"RESULT fail: {e}")
            return 1
        return 0
    data = render_bytes(load_transcript())
    GIF.parent.mkdir(parents=True, exist_ok=True)
    GIF.write_bytes(data)
    write_poster()
    print(f"wrote {GIF.relative_to(ROOT)} ({len(data)} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
