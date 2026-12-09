"""Builds the Kiloframe icon from the Zenith eagle mark (same family as Kilowatcher's).

Inputs (white artwork on transparent background):
  assets/zenith-mark.png   the eagle-in-diamond mark
  assets/zenith-logo.png   the full "THE ZENITH" logo
Outputs:
  kiloframe/static/logo.png, logo.ico   app / tray / window icon
  kiloframe/static/zenith-logo.png      wordmark used in the sidebar
  assets/kiloframe-logo.png             1024 px icon for the README and site

Style: the Zenith BPT purple -> blue tile, with an orange film-frame badge
(Kilowatcher has an amber lightning badge in the same place).

Run:  .venv\\Scripts\\python tools\\make_logo.py
"""
import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

S = 1024
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "kiloframe" / "static"
ACCENT, ACCENT2 = (106, 76, 226), (37, 125, 224)      # dashboard --accent / --accent-2
ORANGE, AMBER = (244, 114, 48), (242, 166, 0)         # series 2 / series 4


def lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def diag_gradient(c1, c2, size=S) -> Image.Image:
    g = Image.new("RGB", (size, size))
    px = g.load()
    for y in range(size):
        for x in range(size):
            px[x, y] = lerp(c1, c2, (x + y) / (2 * size - 2))
    return g


def draw() -> Image.Image:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    tile = Image.new("L", (S, S), 0)
    ImageDraw.Draw(tile).rounded_rectangle([0, 0, S - 1, S - 1], radius=240, fill=255)
    img.paste(diag_gradient(ACCENT, ACCENT2), (0, 0), tile)

    mark = Image.open(ROOT / "assets" / "zenith-mark.png").convert("RGBA")
    mh = 700
    mw = round(mark.width * mh / mark.height)
    mark = mark.resize((mw, mh), Image.LANCZOS)
    mx, my = (S - mw) // 2 - 20, (S - mh) // 2 - 10
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    shadow.paste((20, 10, 60, 110), (mx + 10, my + 18), mark.getchannel("A"))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(22)))
    img.alpha_composite(mark, (mx, my))

    # orange film-frame badge, bottom-right
    cx, cy, w, h = 770, 790, 330, 250
    box = [cx - w // 2, cy - h // 2, cx + w // 2, cy + h // 2]
    ring = Image.new("L", (S, S), 0)
    ImageDraw.Draw(ring).rounded_rectangle([box[0] - 22, box[1] - 22, box[2] + 22, box[3] + 22],
                                           radius=70, fill=255)
    img.paste(lerp(ACCENT, ACCENT2, .85), (0, 0), ring)
    badge = Image.new("L", (S, S), 0)
    ImageDraw.Draw(badge).rounded_rectangle(box, radius=50, fill=255)
    grad = Image.new("RGB", (S, S))
    gd = ImageDraw.Draw(grad)
    for y in range(box[1], box[3] + 1):
        gd.line([(box[0], y), (box[2], y)], fill=lerp(AMBER, ORANGE, (y - box[1]) / h))
    img.paste(grad, (0, 0), badge)
    d = ImageDraw.Draw(img)
    # sprocket holes top and bottom, and the picture window in the middle
    for i in range(5):
        x = box[0] + 40 + i * 62
        d.rounded_rectangle([x, box[1] + 18, x + 30, box[1] + 44], radius=6, fill=(255, 255, 255, 255))
        d.rounded_rectangle([x, box[3] - 44, x + 30, box[3] - 18], radius=6, fill=(255, 255, 255, 255))
    d.rounded_rectangle([box[0] + 40, box[1] + 64, box[2] - 40, box[3] - 64], radius=14,
                        fill=(255, 255, 255, 255))

    alpha = Image.composite(img.getchannel("A"), Image.new("L", (S, S), 0), tile)
    img.putalpha(alpha)
    return img


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    big = draw()
    big.resize((512, 512), Image.LANCZOS).save(OUT / "logo.png")
    big.save(OUT / "logo.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64),
                                      (128, 128), (256, 256)])
    big.save(ROOT / "assets" / "kiloframe-logo.png")
    shutil.copy(ROOT / "assets" / "zenith-logo.png", OUT / "zenith-logo.png")
    print("written to", OUT)
