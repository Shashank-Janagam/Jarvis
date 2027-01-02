"""Run python logo_concepts.py with Pillow and NumPy installed."""
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from generate_logo import render

OUT = Path("jarvis-logo/concepts")
NAMES = ["Original", "Polar", "Tide", "Eclipse", "Silk", "Halo"]


def concept(name, size=1024):
    if name == "Original":
        return render(size)
    axis = (np.arange(size, dtype=np.float32) + .5 - size/2) / (.4*size)
    x, y = np.meshgrid(axis, axis)
    r = np.hypot(x,y)
    def glow(cx, cy, w):
        return np.exp(-((x-cx)**2+(y-cy)**2)/w**2)
    if name == "Polar":
        t = .12 + .35*(1-y) + .42*glow(-.42,-.52,.52) - .16*x
        colors = "04107e 0735ee 008cff 5ddaff e7ffff"
    elif name == "Tide":
        h = y + .34*x + .14*np.sin(3.5*x)
        t = .12 + .35*(1+y) + .43*np.exp(-((h-.08)/.31)**2) - .12*x
        colors = "061258 1431cc 006bff 30beff c2faff"
    elif name == "Eclipse":
        t = .08 + .68*r**3 + .31*y - .22*x + .16*glow(-.5,.6,.45)
        colors = "030e51 1427b8 005eff 00baff acfaff"
    elif name == "Silk":
        t = .5 + .31*np.sin(3.7*x-2*y+2*r*r) + .27*y + .08*x
        colors = "191798 313df2 007aff 30caff c1efff"
    else:
        t = .17 + .88*glow(.14,-.16,.66) + .12*y - .12*x
        colors = "121ba9 004aef 009fff 65dfff e2ffff"
    palette = np.array([list(bytes.fromhex(c)) for c in colors.split()])
    rgb = [np.interp(t, np.linspace(0,1,len(palette)), channel) for channel in palette.T]
    alpha = 255*np.clip((1-r)*size*.4+.5,0,1)
    return Image.fromarray(np.dstack([*rgb,alpha]).astype('uint8'))


def main():
    OUT.mkdir(exist_ok=True, parents=True)
    board = Image.new("RGB",(1080,840),"#f6f8fc")
    draw = ImageDraw.Draw(board)
    font = ImageFont.truetype("segoeui.ttf",24)
    for i,name in enumerate(NAMES):
        dot = concept(name)
        dot.save(OUT/(name.lower()+".png"))
        x,y = i%3*360, i//3*420
        preview = dot.resize((300,300),Image.Resampling.LANCZOS)
        board.paste(preview,(x+30,y+10),preview)
        draw.text((x+180,y+328),name,font=font,anchor="mm",fill="#172342")
        draw.rounded_rectangle((x+117,y+355,x+243,y+401),23,fill="#080c14")
        for offset,size in [(144,36),(188,24),(219,16)]:
            icon = dot.resize((size,size),Image.Resampling.LANCZOS)
            board.paste(icon,(x+offset-size//2,y+378-size//2),icon)
    board.save(OUT/"comparison.png")


if __name__ == "__main__":
    main()
