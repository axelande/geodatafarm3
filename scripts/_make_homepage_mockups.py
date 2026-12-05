# -*- coding: utf-8 -*-
"""Generates illustration mockups of the new Copernicus satellite tab for the
homepage. These approximate the plugin's Qt styling (Segoe UI, #3574b0
buttons); swap them for real screenshots when convenient.

Output: docs/homepage/*.png
"""
import os
from PIL import Image, ImageDraw, ImageFont

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "docs", "homepage")
os.makedirs(OUT, exist_ok=True)

FONT = "C:/Windows/Fonts/segoeui.ttf"
FONT_B = "C:/Windows/Fonts/segoeuib.ttf"

BLUE = (53, 116, 176)          # #3574b0
BLUE_D = (42, 95, 143)
INK = (33, 37, 41)
MUTED = (108, 117, 125)
MID = (200, 205, 210)
BASE = (255, 255, 255)
WIN = (247, 248, 250)
FIELD_BG = (252, 252, 253)
SCALE = 2                      # render at 2x for crispness


def f(size, bold=False):
    return ImageFont.truetype(FONT_B if bold else FONT, size * SCALE)


def px(v):
    return v * SCALE


class Canvas:
    def __init__(self, w, h, bg=WIN):
        self.img = Image.new("RGB", (px(w), px(h)), bg)
        self.d = ImageDraw.Draw(self.img)

    def text(self, x, y, s, size=9, bold=False, color=INK):
        self.d.text((px(x), px(y)), s, font=f(size, bold), fill=color)

    def rrect(self, x, y, w, h, r=3, fill=None, outline=None, width=1):
        self.d.rounded_rectangle(
            [px(x), px(y), px(x + w), px(y + h)], radius=px(r),
            fill=fill, outline=outline, width=max(1, px(width) // 1))

    def line(self, x, y, w, color=MID):
        self.d.line([px(x), px(y), px(x + w), px(y)], fill=color, width=SCALE)

    def field(self, x, y, w, h, placeholder="", value="", muted=True):
        self.rrect(x, y, w, h, 3, fill=FIELD_BG, outline=MID, width=1)
        if value:
            self.text(x + 6, y + (h - 9) / 2 - 1, value, 9, color=INK)
        elif placeholder:
            self.text(x + 6, y + (h - 9) / 2 - 1, placeholder, 9,
                      color=MUTED if muted else INK)

    def combo(self, x, y, w, h, value=""):
        self.field(x, y, w, h, value=value)
        ax = x + w - 14
        ay = y + h / 2
        self.d.polygon([(px(ax), px(ay - 2)), (px(ax + 7), px(ay - 2)),
                        (px(ax + 3.5), px(ay + 3))], fill=MUTED)

    def button(self, x, y, w, h, label, primary=True):
        fill = BLUE if primary else WIN
        self.rrect(x, y, w, h, 3, fill=fill)
        tw = self.d.textlength(label, font=f(8, False))
        self.text(x + (px(w) - tw) / (2 * SCALE), y + (h - 8) / 2,
                  label, 8, color=BASE if primary else INK)

    def save(self, name):
        self.img.save(os.path.join(OUT, name))
        print("wrote", os.path.join(OUT, name))


# ---------------------------------------------------------------------------
# 1. Full satellite tab (hero image)
# ---------------------------------------------------------------------------
c = Canvas(600, 580)
x = 18
y = 16
c.text(x, y, "Satellite NDVI & guide files", 13, bold=True)
y += 26
intro = [
    "Through satellite imagery it is possible to track the growth of biomass.",
    "For all of Europe the plugin fetches Sentinel-2 imagery directly from",
    "Copernicus. Create a free Copernicus account, add an OAuth client in the",
    "dashboard and paste the client id and secret once below.",
]
for ln in intro:
    c.text(x, y, ln, 9, color=MUTED)
    y += 15
y += 6

# Links row
c.text(x, y + 3, "Links:", 9, color=MUTED)
c.button(x + 42, y, 70, 20, "cropsat.se")
c.button(x + 118, y, 100, 20, "geodatafarm.com")
c.button(x + 224, y, 130, 20, "Copernicus dashboard")
y += 32
c.line(x, y, 524)
y += 12

# Field row
c.text(x, y + 4, "Select field:", 9)
c.combo(x + 78, y, 130, 22, "Norra gärdet")
c.button(x + 218, y, 110, 22, "Update field list")
y += 34

# Credentials
c.text(x, y, "Copernicus credentials", 9, bold=True)
y += 18
c.text(x, y + 4, "Client id:", 9)
c.field(x + 64, y, 150, 22, value="sh-3f8a1c20-...")
c.text(x + 226, y + 4, "Client secret:", 9)
c.field(x + 304, y, 150, 22, value="•" * 16)
c.button(x + 462, y, 44, 22, "Save", primary=True)
y += 34

# Search row
c.text(x, y + 4, "From:", 9)
c.combo(x + 40, y, 92, 22, "2024-04-01")
c.text(x + 144, y + 4, "To:", 9)
c.combo(x + 168, y, 92, 22, "2024-09-30")
c.text(x + 272, y + 4, "Max cloud %:", 9)
c.field(x + 348, y, 44, 22, value="40")
c.button(x + 402, y, 104, 22, "Search images")
y += 34

# Image date row
c.text(x, y + 4, "Image date:", 9)
c.combo(x + 72, y, 220, 22, "2024-07-18  (8% cloud)")
c.button(x + 300, y, 120, 22, "Fetch & process")
y += 34
c.line(x, y, 524)
y += 12

# --- True-color preview (right column), aligned with the index block ---
panel_y = y
pv_x, pv_w, pv_h = x + 320, 230, 158
c.text(pv_x, panel_y - 14, "True-color preview", 9, bold=True)
c.rrect(pv_x, panel_y, pv_w, pv_h, 4, fill=(112, 138, 74), outline=MID, width=1)
# A few patches to suggest in-field vegetation variation.
for (ox, oy, ow, oh, col) in [
        (16, 14, 120, 80, (92, 120, 56)),
        (96, 60, 110, 78, (140, 160, 92)),
        (28, 92, 86, 52, (122, 96, 58)),
        (150, 18, 64, 50, (96, 126, 60))]:
    c.d.ellipse([px(pv_x + ox), px(panel_y + oy),
                 px(pv_x + ox + ow), px(panel_y + oy + oh)], fill=col)
c.rrect(pv_x, panel_y, pv_w, pv_h, 4, outline=MID, width=1)

# --- Index + value mapping (left column) ---
y = panel_y
c.text(x, y + 3, "Select index", 9)
c.rrect(x + 80, y - 4, 160, 30, 3, outline=MID, width=1)
c.d.ellipse([px(x + 92), px(y + 3), px(x + 100), px(y + 11)], outline=BLUE,
            width=SCALE, fill=BLUE)
c.text(x + 104, y + 1, "NDVI", 9)
c.d.ellipse([px(x + 152), px(y + 3), px(x + 160), px(y + 11)], outline=MID,
            width=SCALE)
c.text(x + 164, y + 1, "MSAVI2", 9)
y += 36
c.text(x, y, "Index value mapping", 9, bold=True)
y += 18
rows = [("0.2 [0.1-0.3]  (12.4 ha)", "200"),
        ("0.4 [0.3-0.5]  (18.9 ha)", "180"),
        ("0.6 [0.5-0.7]  (21.1 ha)", "150")]
for label, val in rows:
    c.text(x, y + 4, label, 9, color=INK)
    c.field(x + 200, y, 80, 20, value=val)
    y += 26

# --- Generate buttons (route to the Guide file tab) ---
y = max(y, panel_y + pv_h) + 10
c.line(x, y, 524)
y += 12
c.button(x, y, 196, 24, "Generate shapefile guide file")
c.button(x + 206, y, 186, 24, "Generate ISOXML guide file")
c.save("satellite_tab_copernicus.png")

# ---------------------------------------------------------------------------
# 2. Three-step strip
# ---------------------------------------------------------------------------
c = Canvas(620, 150)
steps = [
    ("1", "Add credentials", ["Paste your Copernicus", "client id & secret once,",
                              "then Save credentials."]),
    ("2", "Search & pick a date", ["Set a date range and max",
                                   "cloud %, search, then pick", "a clear date."]),
    ("3", "Build the guide file", ["Fetch & process the image,",
                                   "tune the mapping and", "generate the guide file."]),
]
cw = 196
for i, (num, title, lines) in enumerate(steps):
    sx = 12 + i * (cw + 8)
    c.rrect(sx, 14, cw, 122, 6, fill=BASE, outline=MID, width=1)
    c.d.ellipse([px(sx + 14), px(28), px(sx + 38), px(52)], fill=BLUE)
    tw = c.d.textlength(num, font=f(12, True))
    c.text(sx + 26 - tw / (2 * SCALE), 33, num, 12, bold=True, color=BASE)
    c.text(sx + 48, 32, title, 11, bold=True)
    yy = 64
    for ln in lines:
        c.text(sx + 16, yy, ln, 9, color=MUTED)
        yy += 16
c.save("copernicus_three_steps.png")
