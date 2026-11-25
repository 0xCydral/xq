#!/usr/bin/env python3
"""Capture an offline xq read and render the README demo deterministically.

Run ``python3 scripts/render_demo.py`` to rebuild the GIF from the checked-in
transcript. Run ``python3 scripts/render_demo.py --capture`` to repeat the real
loopback-fixture capture and replace the transcript. Rendering needs Pillow;
capture and checks use the xq standard-library runtime.
"""

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
TRANSCRIPT = ROOT / "scripts" / "demo_transcript.json"
GIF = ROOT / "docs" / "assets" / "demo.gif"
FIXTURE = ROOT / "fixtures" / "fx_status_theo.json"
POST_ID = "2107615261893464226"
COMMAND = f"python3 xq.py get {POST_ID} --stats"
REBUILD_COMMAND = "python3 scripts/render_demo.py --capture"
WIDTH, BAR, PAD, FONT_SIZE, LINE = 920, 40, 24, 18, 28
BG, CHROME, TEXT, MUTED, PROMPT, FOOTER = (
    (13, 17, 23), (22, 27, 34), (201, 209, 217), (125, 133, 144),
    (63, 185, 80), (88, 196, 220),
)
FONT = ImageFont.load_default(size=FONT_SIZE)


def compact_newlines(text):
    return str(text).replace("\r\n", "\n").replace("\n", "↵")


def sanitize_output(raw, fixture):
    status = fixture["status"]
    author = status["author"]["screen_name"]
    quote = status.get("quote") or {}
    replacements = [
        (compact_newlines(status.get("text", "")),
         "A coding assistant generated five UI mockups and rendered them in the thread."),
    ]
    if quote:
        replacements.append((
            compact_newlines(quote.get("text", "")),
            "A coding tool added in-app visualizations, with a contributor credited for the work.",
        ))
    output = raw
    for source, neutral in replacements:
        output = output.replace(source, neutral)
    output = re.sub(rf"@{re.escape(author)}\b", "[author]", output, flags=re.IGNORECASE)
    if quote and quote["author"]["screen_name"].lower() != author.lower():
        output = re.sub(rf"@{re.escape(quote['author']['screen_name'])}\b", "[quoted author]", output,
                        flags=re.IGNORECASE)
    output = re.sub(r"(?i)\b(?:token|secret|password|api[_-]?key)\s*[:=]\s*\S+", "[redacted]", output)
    output = re.sub(r"(?i)\bBearer\s+\S+", "[redacted]", output)
    output = re.sub(r"(?:/home|/Users|/media)/[^\s|]+", "[path]", output)
    output = re.sub(r"[A-Za-z]:\\Users\\[^\s|]+", "[path]", output)
    return output.rstrip() + "\n"


def wrap_line(text, max_width):
    """Wrap at spaces without clipping long tokens, using the rendered font width."""
    lines = []
    remaining = text
    while FONT.getlength(remaining) > max_width:
        end = 1
        while end < len(remaining) and FONT.getlength(remaining[:end + 1]) <= max_width:
            end += 1
        split = remaining.rfind(" ", 0, end + 1)
        if split < max_width // 3:
            split = end
        lines.append(remaining[:split].rstrip())
        remaining = remaining[split:].lstrip()
    lines.append(remaining)
    return lines


def wrap_output(text, prefix=""):
    lines = []
    for source in text.rstrip("\n").split("\n"):
        lines.extend(wrap_line(prefix + source if not lines else source, WIDTH - PAD * 2))
    return lines


def draw_terminal(lines, cursor, height):
    image = Image.new("RGB", (WIDTH, height), BG)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, WIDTH, BAR), fill=CHROME)
    draw.text((PAD, BAR // 2), "xq", font=FONT, fill=TEXT, anchor="lm")
    draw.text((WIDTH - PAD, BAR // 2), "recorded fixture | offline", font=FONT, fill=MUTED, anchor="rm")
    for index, line in enumerate(lines):
        y = BAR + PAD + index * LINE
        color = FOOTER if line.startswith("# ") else PROMPT if line.startswith("$ ") else TEXT
        draw.text((PAD, y), line, font=FONT, fill=color)
    if cursor and lines:
        y = BAR + PAD + (len(lines) - 1) * LINE
        x = PAD + FONT.getlength(lines[-1]) + 3
        draw.rectangle((x, y + 3, x + 9, y + 21), fill=TEXT)
    return image


def make_timeline(transcript):
    command = "$ " + transcript["command"]
    output = wrap_output(transcript["output"])
    frames = [([], 300, False)]
    for end in range(2, len(command) + 1, 2):
        frames.append(([command[:end]], 70, True))
    frames.append(([command], 300, True))
    visible = [command]
    for index, line in enumerate(output):
        visible.append(line)
        frames.append((list(visible), 2400 if index == len(output) - 1 else 220, False))
    return frames


def render_bytes(transcript):
    timeline = make_timeline(transcript)
    height = BAR + PAD * 2 + max(len(lines) for lines, _, _ in timeline) * LINE
    frames = [draw_terminal(lines, cursor, height) for lines, _, cursor in timeline]
    palette = frames[-1].convert("P", palette=Image.ADAPTIVE, colors=64)
    quantized = [frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame in frames]
    buffer = io.BytesIO()
    quantized[0].save(
        buffer, format="GIF", save_all=True, append_images=quantized[1:],
        duration=[duration for _, duration, _ in timeline], loop=0, optimize=True, disposal=1,
    )
    return buffer.getvalue()


def inspect_gif(data):
    with Image.open(io.BytesIO(data)) as image:
        assert image.format == "GIF", "demo is not a GIF"
        width, height = image.size
        durations = []
        for frame in range(image.n_frames):
            image.seek(frame)
            image.load()
            durations.append(image.info.get("duration", 0))
    return width, height, durations


def validate_transcript(transcript):
    assert transcript["command"] == COMMAND
    assert transcript["rebuild_command"] == REBUILD_COMMAND
    assert transcript["output"].splitlines()[-1].startswith("# ok cmd=get n=1 src=fx cache=miss ms=")
    assert "@" not in transcript["output"], "demo contains an account handle"
    assert not re.search(r"/(?:home|Users|media)/|[A-Za-z]:\\Users\\", json.dumps(transcript))


def check():
    transcript = json.loads(TRANSCRIPT.read_text(encoding="utf-8"))
    validate_transcript(transcript)
    data = GIF.read_bytes()
    width, height, durations = inspect_gif(data)
    assert 800 <= width <= 1000, f"width out of range: {width}"
    assert len(data) < 2 * 1024 * 1024, f"GIF exceeds 2 MiB: {len(data)} bytes"
    assert len(durations) > 1, "GIF is not animated"
    assert 5000 <= sum(durations) <= 15000, f"duration out of range: {sum(durations)} ms"
    assert 2000 <= durations[-1] <= 3000, f"final hold out of range: {durations[-1]} ms"
    assert render_bytes(transcript) == data, "GIF is stale; run python3 scripts/render_demo.py"
    assert render_bytes(transcript) == data, "render is not deterministic"
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert '[![Animated xq get reading a recorded post fixture' in readme, "README demo link is missing"
    assert transcript["command"] in readme, "README command is missing"
    assert transcript["output"].rstrip() in readme, "README text equivalent is missing"
    print(f"check: ok; {width}x{height}; {len(durations)} frames; {sum(durations) / 1000:.2f}s; "
          f"final hold {durations[-1] / 1000:.2f}s; {len(data)} bytes")


def capture():
    fixture_bytes = FIXTURE.read_bytes()
    fixture = json.loads(fixture_bytes)
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            if self.path != f"/2/status/{POST_ID}":
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(fixture_bytes)))
            self.end_headers()
            self.wfile.write(fixture_bytes)

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix="xq-demo-") as home:
            env = {
                "PATH": os.defpath, "HOME": home, "TMPDIR": home, "PYTHONUTF8": "1",
                "PYTHONIOENCODING": "utf-8", "LC_ALL": "C.UTF-8", "XQ_HOME": home,
                "XQ_DB": os.path.join(home, "demo.db"), "XQ_SESSION_FALLBACK": "0",
                "XQ_FX_BASE": f"http://127.0.0.1:{server.server_port}/2",
            }
            result = subprocess.run(
                ["python3", "xq.py", "get", POST_ID, "--stats"], cwd=ROOT, env=env,
                capture_output=True, text=True, timeout=10, check=False,
            )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
    assert result.returncode == 0, f"xq capture failed: {result.stderr.strip()}"
    assert requests == [f"/2/status/{POST_ID}"], f"unexpected fixture requests: {requests}"
    transcript = {
        "title": "Read one post from a recorded FxTwitter fixture",
        "command": COMMAND,
        "action": "Run xq against a loopback server serving a checked-in single-post fixture, "
                  "with a temporary store and browser fallback disabled.",
        "fixture_sha256": hashlib.sha256(fixture_bytes).hexdigest(),
        "output": sanitize_output(result.stdout, fixture),
        "sanitization": [
            "Account handles were replaced with role labels.",
            "Post and quoted-post text were replaced with neutral summaries.",
            "The real status footer and elapsed milliseconds were retained.",
        ],
        "rebuild_command": REBUILD_COMMAND,
    }
    validate_transcript(transcript)
    TRANSCRIPT.write_text(json.dumps(transcript, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    GIF.parent.mkdir(parents=True, exist_ok=True)
    GIF.write_bytes(render_bytes(transcript))
    print("capture: ok; one loopback fixture request; no live account or browser fallback")
    print(transcript["output"].splitlines()[-1])


def selftest():
    fixture = {
        "status": {
            "text": "Private draft from @sample_author",
            "author": {"screen_name": "sample_author"},
            "quote": {"text": "Reply from @sample_quote", "author": {"screen_name": "sample_quote"}},
        },
    }
    raw = ("2107615261893464226 @sample_author | Private draft from @sample_author\n"
           "  > q 1 @sample_quote: Reply from @sample_quote\n"
           "  token=hidden /home/example/private\n"
           "# ok cmd=get n=1 src=fx cache=miss ms=7\n")
    clean = sanitize_output(raw, fixture)
    assert "sample_author" not in clean and "sample_quote" not in clean
    assert "Private draft" not in clean and "hidden" not in clean and "/home/" not in clean
    assert clean.startswith("2107615261893464226 [author] | A coding assistant")
    assert clean.endswith("# ok cmd=get n=1 src=fx cache=miss ms=7\n")
    wrapped = wrap_line("alpha beta gamma " * 20, 180)
    assert len(wrapped) > 1 and all(FONT.getlength(line) <= 180 for line in wrapped)
    transcript = json.loads(TRANSCRIPT.read_text(encoding="utf-8"))
    validate_transcript(transcript)
    timeline = make_timeline(transcript)
    assert 5000 <= sum(duration for _, duration, _ in timeline) <= 15000
    assert 2000 <= timeline[-1][1] <= 3000
    assert render_bytes(transcript) == render_bytes(transcript)
    print("selftest: ok; sanitize, wrap, timing, deterministic GIF")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--capture", action="store_true", help="recapture the loopback fixture transcript")
    action.add_argument("--check", action="store_true", help="decode and validate the checked-in GIF")
    action.add_argument("--selftest", action="store_true", help="run plain logic assertions")
    args = parser.parse_args()
    if args.capture:
        capture()
    elif args.check:
        check()
    elif args.selftest:
        selftest()
    else:
        transcript = json.loads(TRANSCRIPT.read_text(encoding="utf-8"))
        validate_transcript(transcript)
        data = render_bytes(transcript)
        GIF.parent.mkdir(parents=True, exist_ok=True)
        GIF.write_bytes(data)
        width, height, durations = inspect_gif(data)
        print(f"wrote docs/assets/demo.gif; {width}x{height}; {len(durations)} frames; "
              f"{sum(durations) / 1000:.2f}s; {len(data)} bytes")


if __name__ == "__main__":
    main()
