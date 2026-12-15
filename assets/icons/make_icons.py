# SPDX-License-Identifier: Apache-2.0
"""Generate Tallyport icons: app .ico, tray state .icos, installer images, sources, preview sheet.

Design: the "tally gate". A violet rounded square (#5B21B6) holding a white arch,
a doorway or port, with two bold lavender tally marks (#C4B5FD) inside it.
Background and symbol are separate layers, so the same art can feed iOS-style
layered icons (light, dark and tinted) later. Tray icons add a status dot in the
corner with a small glyph, so state never relies on colour alone.
Large art (32 px and up) and hand-tuned small art (16 to 24 px) are drawn separately.
"""
import io
import os

import cairosvg
from PIL import Image, ImageDraw, ImageFont

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
os.makedirs(OUT, exist_ok=True)

VIOLET = "#5B21B6"
LAVENDER = "#C4B5FD"
DARK_BG = "#1C1C1E"

STATES = {
    # state: (dot colour, glyph colour, glyph)
    "ok":      ("#22C55E", "#FFFFFF", "check"),
    "syncing": ("#3B82F6", "#FFFFFF", "sync"),
    "warning": ("#F59E0B", "#3A2600", "bang"),
    "error":   ("#EF4444", "#FFFFFF", "cross"),
}


def glyph(kind, cx, cy, r, color):
    """Status glyph inside a dot of radius r centred on (cx, cy)."""
    w = r * 0.30
    if kind == "check":
        return (f"<path d='M{cx - r*0.45:.2f} {cy + r*0.02:.2f} L{cx - r*0.12:.2f} {cy + r*0.35:.2f} "
                f"L{cx + r*0.48:.2f} {cy - r*0.30:.2f}' stroke='{color}' stroke-width='{w:.2f}' "
                f"fill='none' stroke-linecap='round' stroke-linejoin='round'/>")
    if kind == "sync":
        a = r * 0.45
        return (f"<path d='M{cx - a:.2f} {cy:.2f} A{a:.2f} {a:.2f} 0 1 1 {cx:.2f} {cy + a:.2f}' "
                f"stroke='{color}' stroke-width='{w:.2f}' fill='none' stroke-linecap='round'/>")
    if kind == "bang":
        return (f"<rect x='{cx - w/2:.2f}' y='{cy - r*0.55:.2f}' width='{w:.2f}' height='{r*0.62:.2f}' "
                f"rx='{w/2:.2f}' fill='{color}'/><circle cx='{cx:.2f}' cy='{cy + r*0.42:.2f}' "
                f"r='{w*0.62:.2f}' fill='{color}'/>")
    d = r * 0.36
    return (f"<path d='M{cx-d:.2f} {cy-d:.2f} L{cx+d:.2f} {cy+d:.2f} M{cx+d:.2f} {cy-d:.2f} "
            f"L{cx-d:.2f} {cy+d:.2f}' stroke='{color}' stroke-width='{w:.2f}' stroke-linecap='round'/>")


def large_svg(state=None, dark=False):
    """66-unit master art. state adds the tray status dot."""
    bg, arch, marks = (DARK_BG, LAVENDER, "#A78BFA") if dark else (VIOLET, "#FFFFFF", LAVENDER)
    dot = ""
    if state:
        c, gc, g = STATES[state]
        dot = (f"<circle cx='51' cy='51' r='13' fill='{c}' stroke='#FFFFFF' stroke-width='3'/>"
               + glyph(g, 51, 51, 13, gc))
    return f"""<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 66 66' width='256' height='256'>
<rect width='66' height='66' rx='15' fill='{bg}'/>
<path d='M15 53 V31 A18 18 0 0 1 51 31 V53' fill='none' stroke='{arch}' stroke-width='4.5' stroke-linecap='round'/>
<line x1='28' y1='29' x2='28' y2='51' stroke='{marks}' stroke-width='5' stroke-linecap='round'/>
<line x1='38' y1='29' x2='38' y2='51' stroke='{marks}' stroke-width='5' stroke-linecap='round'/>
{dot}
</svg>"""


def small_svg(state=None):
    """Hand-tuned 16-unit art: heavier strokes, bigger dot."""
    dot = ""
    if state:
        c, gc, g = STATES[state]
        dot = (f"<circle cx='12' cy='12' r='3.8' fill='{c}' stroke='#FFFFFF' stroke-width='0.9'/>"
               + glyph(g, 12, 12, 3.8, gc))
    return f"""<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16' width='16' height='16'>
<rect x='0.5' y='0.5' width='15' height='15' rx='3.6' fill='{VIOLET}'/>
<path d='M3.9 13 V7.6 A4.1 4.1 0 0 1 12.1 7.6 V13' fill='none' stroke='#FFFFFF' stroke-width='1.6' stroke-linecap='round'/>
<line x1='6.7' y1='7' x2='6.7' y2='12.2' stroke='{LAVENDER}' stroke-width='1.6' stroke-linecap='round'/>
<line x1='9.3' y1='7' x2='9.3' y2='12.2' stroke='{LAVENDER}' stroke-width='1.6' stroke-linecap='round'/>
{dot}
</svg>"""


def render(svg, size):
    png = cairosvg.svg2png(bytestring=svg.encode(), output_width=size, output_height=size)
    return Image.open(io.BytesIO(png)).convert("RGBA")


def art(size, state=None, dark=False):
    return render(small_svg(state) if size <= 24 and not dark else large_svg(state, dark), size)


def save_ico(path, sizes, state=None):
    imgs = [art(s, state) for s in sizes]
    imgs[-1].save(path, format="ICO", sizes=[(s, s) for s in sizes], append_images=imgs[:-1])


# Sources (layered SVG masters) and a 1024 px master for store or iOS-style use
for name, svg in (("tallyport.svg", large_svg()), ("tallyport-dark.svg", large_svg(dark=True)),
                  ("tallyport-16.svg", small_svg())):
    with open(os.path.join(OUT, name), "w") as f:
        f.write(svg)
art(1024).save(os.path.join(OUT, "tallyport-1024.png"))
art(1024, dark=True).save(os.path.join(OUT, "tallyport-dark-1024.png"))

# App icon: executables (taskbar, Explorer, Task Manager), shortcuts, Start menu, installer
save_ico(os.path.join(OUT, "tallyport.ico"), [16, 20, 24, 32, 40, 48, 64, 128, 256])
for s in (16, 32, 48, 256):
    art(s).save(os.path.join(OUT, f"tallyport-{s}.png"))

# Tray icons, one per state, sizes for 100 to 200% display scaling
for st in STATES:
    save_ico(os.path.join(OUT, f"tray-{st}.ico"), [16, 20, 24, 32], st)

# Inno Setup wizard small image (top-right of wizard pages), 100% and 200%
for s in (55, 110):
    bg = Image.new("RGB", (s, s), "white")
    ic = art(int(s * 0.86))
    bg.paste(ic, ((s - ic.width) // 2, (s - ic.height) // 2), ic)
    bg.save(os.path.join(OUT, f"wizard-small-{s}.bmp"))

# Preview sheet
W, H = 980, 560
sheet = Image.new("RGB", (W, H), "#F3F3F3")
d = ImageDraw.Draw(sheet)
try:
    font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 15)
    bold = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 17)
except OSError:
    font = bold = ImageFont.load_default()
d.text((24, 18), "Tallyport icon", fill="#1A1A1A", font=bold)
d.text((24, 42), "App, installer, shortcuts, Start menu and Task Manager; dark variant at right", fill="#555", font=font)
x = 24
for s in (256, 128, 64, 48, 32, 24, 16):
    im = art(s)
    sheet.paste(im, (x, 330 - s), im)
    d.text((x, 340), f"{s}px", fill="#555", font=font)
    x += s + 26
dk = art(128, dark=True)
sheet.paste(dk, (W - 24 - 128, 330 - 128), dk)
d.text((W - 24 - 128, 340), "dark", fill="#555", font=font)
d.text((24, 390), "Tray states (16 px, shown at 2x and 1x)", fill="#1A1A1A", font=bold)
for row, (bgc, fg) in enumerate((("#E6E6E6", "#1A1A1A"), ("#202020", "#EEEEEE"))):
    y = 422 + row * 56
    d.rectangle([24, y, W - 24, y + 48], fill=bgc)
    xx = 40
    for st in STATES:
        im1 = art(16, st)
        im2 = im1.resize((32, 32), Image.NEAREST)
        sheet.paste(im2, (xx, y + 8), im2)
        sheet.paste(im1, (xx + 42, y + 16), im1)
        d.text((xx + 68, y + 15), st, fill=fg, font=font)
        xx += 228
sheet.save(os.path.join(OUT, "preview.png"))
print(sorted(os.listdir(OUT)))
