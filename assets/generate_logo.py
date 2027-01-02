"""Generate the Jarvis dot. Requires Pillow >= 9.1. Run python generate_logo.py."""
import argparse
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw

STOPS = [(0, "#061DA8"), (0.42, "#005BFF"), (0.72, "#009BFF"), (1, "#83D8FF")]
ICON_SIZES = [(n, n) for n in (16, 24, 32, 48, 64, 128, 256)]


def svg():
    stops = "".join(f'<stop offset="{t}" stop-color="{c}"/>' for t, c in STOPS)
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="1024" height="1024">
  <defs>
    <linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">{stops}</linearGradient>
    <radialGradient id="mist" cx="20%" cy="90%" r="60%">
      <stop stop-color="#F8FAFC" stop-opacity=".42"/>
      <stop offset="1" stop-color="#F8FAFC" stop-opacity="0"/>
    </radialGradient>
  </defs>
  <circle cx="50" cy="50" r="40" fill="url(#sky)"/>
  <circle cx="50" cy="50" r="40" fill="url(#mist)"/>
</svg>
"""


def render(size):
    diameter = 2 * round(size * 0.4)
    margin = (size - diameter) // 2
    sky = Image.new("RGB", (1, diameter))
    for (a, first), (b, last) in zip(STOPS, STOPS[1:]):
        colors = list(zip(ImageColor.getrgb(first), ImageColor.getrgb(last)))
        for y in range(round(a * diameter), round(b * diameter)):
            t = ((y + 0.5) / diameter - a) / (b - a)
            sky.putpixel((0, y), tuple(round(i + t * (j - i)) for i, j in colors))
    dot = sky.resize((diameter, diameter), Image.Resampling.NEAREST)

    # Map the lower-left highlight into the central disk of Pillow's radial ramp.
    ramp = Image.radial_gradient("L").point(lambda v: round(max(0, 255 - v * 2**0.5) * 0.42))
    scale = ramp.width / (1.2 * diameter)
    mist = ramp.transform(dot.size, Image.Transform.AFFINE,
                          (scale, 0, 128 - scale * diameter * 0.2,
                           0, scale, 128 - scale * diameter * 0.9),
                          Image.Resampling.BILINEAR)
    dot.paste("#F8FAFC", (0, 0, diameter, diameter), mist)

    # Supersample just the alpha channel to keep large exports economical.
    width = diameter * 3
    mask = Image.new("L", (width, width))
    ImageDraw.Draw(mask).ellipse((0, 0, width - 1, width - 1), fill=255)
    dot.putalpha(mask.resize(dot.size, Image.Resampling.BOX))
    canvas = Image.new("RGBA", (size, size))
    canvas.paste(dot, (margin, margin))
    return canvas


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("jarvis-logo"))
    out = parser.parse_args().out
    out.mkdir(parents=True, exist_ok=True)
    (out / "jarvis.svg").write_text(svg(), encoding="utf-8")
    master = render(4096)
    for size in (4096, 1024, 512, 256):
        image = master if size == 4096 else master.resize((size, size), Image.Resampling.LANCZOS)
        image.save(out / f"jarvis-{size}.png")
    image.save(out / "jarvis.ico", sizes=ICON_SIZES)


if __name__ == "__main__":
    main()

