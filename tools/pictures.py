#!/usr/bin/env python3
"""
Makes the README's pictures in docs/, with Playwright.

    python tools/console_demo.py --clock 22:31:05 --speed 12 --record console.json
    python tools/pictures.py --recording console.json --font cascadia-mono-latin-400-normal.woff2

- hero.png and hero-dark.png, from tools/pictures/hero.html
- how-it-works.png and how-it-works-dark.png, from tools/pictures/how-it-works.html
- console.png (the whole recorded session) and console-in-motion.gif (the session line by line), drawn
  as a Windows Terminal window around the lines console_demo.py recorded, typed commands in bold

Pictures are taken at twice their size for sharp text, then saved with a palette of colours to keep
them light. --font embeds a Cascadia Mono font file (with its bold, if it sits beside it); without it,
the font installed on the PC is used (Windows has Cascadia Mono). The pages use Inter where installed.
--only picks some of them: hero, how, console.
"""

from __future__ import annotations

import argparse
import base64
import html
import io
import json
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PAGES = Path(__file__).resolve().parent / "pictures"
TITLE = r"C:\WINDOWS\system32\cmd.exe - python autotp.py"

PAGE = """<!doctype html><html><head><meta charset="utf-8"><style>
{font}
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
html, body {{ background: transparent; }}
body {{ padding: {pad}px; width: {outer_w}px; }}
.win {{ width: {win_w}px; background: #0c0c0c; border: 1px solid #3c3c3c; border-radius: 8px; overflow: hidden;
        box-shadow: 0 18px 40px rgba(0,0,0,.45), 0 2px 8px rgba(0,0,0,.35);
        font-family: "Segoe UI", Inter, system-ui, sans-serif; }}
.bar {{ height: 40px; background: #202020; display: flex; align-items: flex-end; padding-left: 10px; }}
.tab {{ height: 32px; background: #0c0c0c; border-radius: 7px 7px 0 0; display: flex; align-items: center;
        gap: 10px; padding: 0 12px 0 14px; color: #f2f2f2; font-size: 13px; }}
.tab .icon {{ font-family: "Cascadia Mono", monospace; font-size: 10px; border: 1px solid #9a9a9a; border-radius: 2px;
              padding: 0 3px; line-height: 12px; color: #e6e6e6; }}
.tab .x {{ color: #a8a8a8; font-size: 13px; margin-left: 6px; }}
.plus {{ color: #d0d0d0; font-size: 17px; padding: 0 14px 7px 16px; }}
.chev {{ margin-bottom: 12px; }}
.ctl {{ margin-left: auto; align-self: flex-start; display: flex; color: #e8e8e8; font-size: 15px; }}
.ctl span {{ width: 46px; height: 32px; display: flex; align-items: center; justify-content: center; }}
.term {{ padding: 12px 18px 16px; }}
pre {{ font-family: "Cascadia Mono", "Cascadia Code", Consolas, monospace; font-size: 14px; line-height: 19px;
       color: #cccccc; height: {body_h}px; overflow: hidden; white-space: pre-wrap; word-break: break-all; }}
b {{ color: #f2f2f2; font-weight: 700; }}
.cur {{ display: inline-block; width: 9px; height: 16px; background: #cccccc; vertical-align: -3px; }}
</style></head><body><div class="win">
<div class="bar"><div class="tab"><span class="icon">&gt;_</span><span>{title}</span><span class="x">&#x2715;</span></div>
<span class="plus">+</span><svg class="chev" width="12" height="8" viewBox="0 0 12 8"><path d="M1 1.5l5 5 5-5" fill="none" stroke="#d0d0d0" stroke-width="1.3"/></svg>
<div class="ctl"><span>&#x2013;</span><span>&#x2610;</span><span>&#x2715;</span></div></div>
<div class="term"><pre><div>{text}</div></pre></div></div></body></html>"""


def render_lines(lines, cursor_after=""):
    out = []
    for line in lines:
        text = html.escape(line["text"])
        out.append(f"<b>{text}</b>" if line["kind"] == "in" else text)
    if cursor_after is not None:
        out.append(html.escape(cursor_after) + '<span class="cur"></span>')
    return "\n".join(out)


def page(lines, win_w, body_h, font_css, pad, cursor_after=""):
    return PAGE.format(font=font_css, pad=pad, outer_w=win_w + 2 * pad, win_w=win_w, body_h=body_h,
                       title=html.escape(TITLE), text=render_lines(lines, cursor_after))


def show(tab, content):
    """Puts a page in the tab and scrolls it to the end, the way a console keeps its last lines in view."""
    tab.set_content(content)
    tab.evaluate("document.fonts.ready")
    tab.evaluate("() => { const pre = document.querySelector('pre'); pre.scrollTop = pre.scrollHeight; }")


def fonts(path):
    """@font-face rules for a Cascadia Mono file and its bold beside it (…-700-… for …-400-…)."""
    css = ""
    if not path:
        return css
    for weight, file in ((400, Path(path)), (700, Path(path.replace("-400-", "-700-")))):
        if file.exists() and (weight == 400 or file != Path(path)):
            data = base64.b64encode(file.read_bytes()).decode()
            css += (f'@font-face {{ font-family: "Cascadia Mono"; font-weight: {weight}; '
                    f'src: url(data:font/woff2;base64,{data}) format("woff2"); }}\n')
    return css


def light(path: Path, soft_edges: bool = False) -> None:
    """Saves a picture again with a palette of colours, which keeps it small.

    soft_edges keeps half see-through pixels (a shadow on nothing); otherwise the picture is matted on
    its own background colour and only fully see-through pixels stay so (rounded corners), which lets
    the palette follow smooth gradients without bands."""
    im = Image.open(path).convert("RGBA")
    if soft_edges:
        im.quantize(colors=256, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE).save(path, optimize=True)
        return
    alpha = im.getchannel("A")
    rgb = Image.new("RGB", im.size, im.getpixel((im.width // 2, 6))[:3])
    rgb.paste(im, mask=alpha)
    palette = rgb.quantize(colors=255, method=Image.Quantize.MEDIANCUT)
    small = rgb.quantize(palette=palette, dither=Image.Dither.NONE)
    small.paste(255, mask=alpha.point(lambda a: 255 if a < 128 else 0))
    small.save(path, optimize=True, transparency=255)


def page_pictures(browser, name, font_css, out):
    """name.png and name-dark.png from tools/pictures/name.html, its first element at twice the size."""
    source = (PAGES / f"{name}.html").read_text(encoding="utf-8")
    source = source.replace("</style>", font_css + "</style>", 1)
    for theme, suffix in (("light", ""), ("dark", "-dark")):
        ctx = browser.new_context(device_scale_factor=2, viewport={"width": 1900, "height": 1200})
        tab = ctx.new_page()
        tab.set_content(source)
        tab.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
        tab.evaluate("document.fonts.ready")
        target = out / f"{name}{suffix}.png"
        tab.locator("body > *").first.screenshot(path=str(target), omit_background=True)
        ctx.close()
        light(target)


def console_pictures(browser, lines, font_css, out):
    end = "Press any key to continue . . . "   # start.bat's pause, after the program stops

    # The whole session.
    ctx = browser.new_context(device_scale_factor=2, viewport={"width": 1400, "height": 900})
    tab = ctx.new_page()
    show(tab, page(lines, 1150, 2000, font_css, 32, end))
    rows = tab.evaluate("() => document.querySelector('pre').firstElementChild.getBoundingClientRect().height")
    show(tab, page(lines, 1150, int(rows), font_css, 32, end))
    tab.locator("body").screenshot(path=str(out / "console.png"), omit_background=True)
    ctx.close()
    light(out / "console.png", soft_edges=True)

    # Line by line: lines that arrived within a moment of each other share a frame, and each frame
    # stays up about as long as the session paused there (between 0.6 and 2 seconds).
    groups = []
    for line in lines:
        at = line.get("at", len(groups))
        if groups and line["kind"] == "out" and at - groups[-1][-1].get("at", at) < 0.25:
            groups[-1].append(line)
        else:
            groups.append([line])
    ctx = browser.new_context(device_scale_factor=1, viewport={"width": 1000, "height": 600})
    tab = ctx.new_page()
    frames, waits, shown = [], [], []
    for i, group in enumerate(groups + [None]):
        if group is None:
            show(tab, page(shown, 980, 19 * 19, font_css, 0, end))  # 19 whole lines
            waits.append(4500)
        else:
            shown += group
            show(tab, page(shown, 980, 19 * 19, font_css, 0, ""))
            nxt = groups[i + 1][0].get("at") if i + 1 < len(groups) else None
            gap = (nxt - group[-1].get("at", 0)) * 1000 if nxt is not None else 1500
            waits.append(int(min(max(gap, 600), 2000)))
        frames.append(Image.open(io.BytesIO(tab.locator(".win").screenshot())).convert("RGB"))
    ctx.close()

    # One shared palette keeps the GIF small and the colours steady between frames.
    palette = frames[-1].quantize(colors=64, method=Image.Quantize.MEDIANCUT)
    gif = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in frames]
    gif[0].save(out / "console-in-motion.gif", save_all=True, append_images=gif[1:], duration=waits,
                loop=0, optimize=True, disposal=1)
    return len(frames)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Make the README's pictures in docs/.")
    parser.add_argument("--recording", help="the JSON from console_demo.py --record (for the console pictures)")
    parser.add_argument("--font", help="a Cascadia Mono font file (.woff2) to embed")
    parser.add_argument("--only", default="hero,how,console", help="some of: hero, how, console")
    parser.add_argument("--out", default=str(ROOT / "docs"), help="folder for the pictures")
    args = parser.parse_args(argv)

    only = {part.strip() for part in args.only.split(",")}
    out = Path(args.out)
    font_css = fonts(args.font)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        if "hero" in only:
            page_pictures(browser, "hero", font_css, out)
            print("hero.png, hero-dark.png")
        if "how" in only:
            page_pictures(browser, "how-it-works", font_css, out)
            print("how-it-works.png, how-it-works-dark.png")
        if "console" in only:
            if not args.recording:
                parser.error("the console pictures need --recording (from console_demo.py --record)")
            lines = json.loads(Path(args.recording).read_text(encoding="utf-8"))
            frames = console_pictures(browser, lines, font_css, out)
            print(f"console.png, console-in-motion.gif ({frames} frames)")
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
