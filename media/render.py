"""Render the illustrated launch film. No desktop capture, models, or network.
Windows + Pillow + numpy + ffmpeg (with libx264). Run from the repo root.
"""
from functools import lru_cache
from math import pi, sin, cos, exp, radians
from pathlib import Path
import os
import subprocess
import tempfile
import wave

import numpy as np
from PIL import Image, ImageDraw, ImageFont

NAME = "Zuruf"
OUT = Path(__file__).resolve().parent
W, H, FPS, DURATION = 1080, 1920, 30, 16
INK, MILK, MINT, ORANGE, BLUE = "#111315", "#F6F5EE", "#82FFD1", "#FF572B", "#214AFF"
GREY, MUTED = "#A7A9AD", "#303438"
FONTS = Path(os.environ["WINDIR"]) / "Fonts"


@lru_cache(maxsize=96)
def face(px, kind):
    return ImageFont.truetype(str(FONTS / (kind + ".ttf")), px)


def label(d, x, y, msg, px, color=MILK, kind="segoeuib", align="lm", limit=1000):
    f = face(px, kind)
    if f.getlength(msg) > limit:
        f = face(int(px * limit / f.getlength(msg)), kind)
    d.text((x, y), msg, fill=color, font=f, anchor=align)


def mono(d, x, y, msg, color=GREY, px=25, align="lm"):
    label(d, x, y, msg, px, color, "CascadiaMono", align)


def ease(x):
    x = min(1, max(0, x))
    return x * x * (3 - 2 * x)


def point(d, x, y, size, color=MINT):
    pts = [(x+a*size, y+b*size) for a, b in
           [(0, 0), (.36, 1), (.54, .58), (1, .4), (0, 0)]]
    d.polygon(pts, color)
    d.line(pts, INK, max(2, int(size/22)), joint="curve")


def mark(d, x, y, s, color=MINT):
    for i, h in enumerate([.36, .75, 1, .57, .3]):
        a = x+i*s*.185
        b = y-h*s*.48
        d.rounded_rectangle((a, b, a+s*.118, 2*y-b), s*.06, color)


def orbit(d, x, y, r, color, t):
    for i in range(19):
        a = radians(-32 + 7*sin(t*2))
        ang = (i-9)/9
        w = r * (.14+.86*cos(pi*ang*.475))
        h = .29*w
        offset = ang*r*.93
        pts = []
        for k in range(81):
            phi = k*pi/40
            u, v = w*cos(phi), h*sin(phi)+offset
            pts.append((x+u*cos(a)-v*sin(a), y+u*sin(a)+v*cos(a)))
        d.line(pts, color, max(2, round(r*.022)), joint="curve")


def poster(t, color):
    art = Image.new("RGB", (612, 762), color)
    d = ImageDraw.Draw(art)
    fg = MILK if color == BLUE else INK
    label(d, 26, 86, "ORBIT", 165, fg, "seguibl", limit=523)
    label(d, 578, 57, "+", 40, fg, "arialbd", "mm")
    d.line((34, 181, 578, 181), fg, 3)
    mono(d, 32, 211, "NIGHT SESSION", fg, 23)
    mono(d, 578, 211, "VOL. 08", fg, 23, "rm")
    orbit(d, 303, 461, 216, fg, t*.24)
    d.ellipse((485, 308, 547, 370), MINT if color != MILK else ORANGE)
    d.line((34, 696, 578, 696), fg, 3)
    mono(d, 32, 726, "BERLIN", fg, 23)
    mono(d, 578, 726, "FRI / 23:00", fg, 23, "rm")
    return art


def cursor(t):
    poses = [(0, 903, 1150), (2.22, 818, 1024), (3.14, 883, 812),
             (3.85, 883, 812), (4.7, 838, 1160), (5.02, 838, 1160),
             (5.7, 883, 929), (6.58, 883, 929), (7.61, 889, 503),
             (8.25, 889, 503), (8.75, 966, 662)]
    for (t0, x, y), (t1, u, v) in zip(poses, poses[1:]):
        if t <= t1:
            k = ease((t-t0)/(t1-t0))
            return x+(u-x)*k-74*sin(pi*k), y+(v-y)*k
    return poses[-1][1:]


def scene(t):
    img = Image.new("RGB", (W, H), INK)
    d = ImageDraw.Draw(img)
    mark(d, 74, 301, 55)
    label(d, 142, 296, NAME, 48)
    mono(d, 1006, 303, "ILLUSTRATED DEMO", GREY, 24, "rm")
    d.rounded_rectangle((68, 446, 1012, 1380), 37, "#24272B", outline="#43464B", width=2)
    mono(d, 120, 503, "orbit.poster", MILK, 30)
    d.rounded_rectangle((781, 468, 970, 543), 36, MILK)
    label(d, 877, 503, "Send", 34, INK, align="mm")
    d.line((70, 563, 1010, 563), "#43464B", 2)
    for x in range(97, 988, 36):
        for y in range(592, 1367, 36):
            d.ellipse((x-1, y-1, x+1, y+1), "#56595B")
    color = MILK if t < 3.2 else BLUE if t < 5.8 else ORANGE
    img.paste(poster(t, color), (134, 591))
    d.rounded_rectangle((799, 608, 964, 1135), 82, INK)
    for i, c in enumerate([MILK, BLUE, ORANGE, MINT]):
        y = 697+i*116
        d.ellipse((842, y-39, 920, y+39), c)
        if color == c:
            d.ellipse((831, y-50, 931, y+50), outline=MILK, width=4)
    for tick in (3.2, 5.8, 7.8):
        k = (t-tick)/.32
        if 0 <= k < 1:
            x, y = cursor(tick)
            r = 12 + k*106
            d.ellipse((x-r, y-r, x+r, y+r), outline=MINT, width=round(9-8*k))
    for i in range(5, 0, -1):
        x, y = cursor(t-i*.022)
        d.ellipse((x-i, y-i, x+i, y+i), MINT)
    point(d, *cursor(t), 87)
    if t >= 7.8:
        img = Image.blend(img, Image.new("RGB", img.size, INK), .66*ease((t-7.8)/.18))
        d = ImageDraw.Draw(img)
        y = int(831 + 86*(1-ease((t-7.8)/.24)))
        d.rounded_rectangle((113, y-53, 967, y+317), 40, MILK)
        mono(d, 169, y+12, "APPROVAL REQUIRED", INK, 28)
        label(d, 165, y+99, "Send poster to Sam?", 65, INK, limit=760)
        d.rounded_rectangle((163, y+185, 386, y+266), 17, "#DCDDD9")
        mono(d, 275, y+225, "Esc", INK, 31, "mm")
        d.rounded_rectangle((412, y+185, 911, y+266), 17, INK)
        mono(d, 660, y+225, "Ctrl + Alt + Enter", MINT, 30, "mm")
    words = [(0, "Make"), (1.67, "Make the"), (1.97, "Make the poster"),
             (2.55, "Make the poster blue."), (4.12, "Wait."), (4.84, "Actually,"),
             (5.18, "Actually, orange."), (6.61, "Send it"), (7.08, "Send it to Sam.")]
    msg = [m for start, m in words if t >= start][-1]
    if t < 8.6:
        for i in range(13):
            a = 6+34*abs(sin(i*2.1+t*7))*sin((i+1)*pi/14)
            x = 467+i*12
            d.rounded_rectangle((x, 1466-a, x+7, 1466+a), 4, MINT)
        label(d, 540, 1554, msg, 80, MILK, align="mm", limit=941)
    else:
        label(d, 540, 1478, "You get the", 91, align="mm")
        label(d, 540, 1580, "last word.", 99, MINT, align="mm")
    return img


def render(t):
    if 1.4 <= t < 10.4:
        return scene(t)
    if t < 1.4:
        img = Image.new("RGB", (W, H), MINT)
        d = ImageDraw.Draw(img)
        mark(d, 83, 368, 84, INK)
        label(d, 902, 365, NAME, 55, INK, align="rm")
        label(d, 68, 680, "Change", 184, INK, "seguibl")
        label(d, 68, 847, "your mind.", 183, INK, "seguibl", limit=934)
        y = 1100-45*ease((t-.32)/.25)
        if t >= .32:
            d.rounded_rectangle((70, y-78, 1000, y+93), 20, INK)
            label(d, 532, y, "Mid-sentence.", 123, MINT, "segoeuib", "mm", 875)
        point(d, 880-264*ease(t/.85), 1490-338*ease(t/.85), 190, MILK)
        return img
    img = Image.new("RGB", (W, H), MINT if t >= 12.6 else INK)
    d = ImageDraw.Draw(img)
    if t < 12.6:
        mono(d, 540, 405, "VOICE  /  WINDOWS", MINT, 36, "mm")
        for i in range(65):
            x = 91 + 14*i
            a = 6 + 134*abs(sin(i*.58+t*4)*sin(i*.206-t*1.4))*sin(pi*i/64)
            d.rounded_rectangle((x, 739-a, x+7, 739+a), 4, MINT)
        point(d, 318+451*ease((t-10.4)/1.65), 766, 117)
        label(d, 540, 1062, "Keep talking.", 132, align="mm", limit=955)
        label(d, 540, 1210, "It keeps up.", 132, MINT, align="mm", limit=950)
        mono(d, 540, 1505, "ESC  ESC   /   STOP", GREY, 32, "mm")
    else:
        mark(d, 455, 539, 190, INK)
        label(d, 540, 818, NAME, 251, INK, "seguibl", "mm", 916)
        label(d, 540, 1047, "An open-source alternative", 63, INK, align="mm", limit=925)
        label(d, 540, 1129, "to OpenAI Skydive.", 63, INK, align="mm")
        d.rounded_rectangle((80, 1311, 1000, 1455), 72, INK)
        label(d, 540, 1378, "github.com/Pusselz/"+NAME.lower(), 55, MILK, "CascadiaMono", "mm", 846)
        point(d, 990-167*ease((t-12.8)/1.1), 1645-228*ease((t-12.8)/1.1), 105, MILK)
    return img


def sound(path):
    rate = 48000
    mix = np.zeros((rate * DURATION, 2))
    noise = np.random.default_rng(31)

    def play(at, length, hz, power, decay, pan=0, mode="tone"):
        u = np.arange(round(rate*length))/rate
        phase = 2*pi*hz*u
        if mode == "tick":
            signal = np.diff(noise.normal(size=len(u)+1))*.32
        elif mode == "kick":
            signal = np.sin(phase + 31*(1-np.exp(-u*31)))
        else:
            signal = np.sin(phase + .54*np.sin(phase*2)*np.exp(-u*15))
        wavelet = signal*power*np.exp(-u*decay)*np.minimum(1, u*500)
        wavelet *= np.minimum(1, (length-u)*75)
        i = int(at*rate)
        buf = mix[i:i+len(u)]
        buf += wavelet[:len(buf), None]*np.array([1-pan, 1+pan])

    for i in range(80):
        t = i*.2
        if 7.8 <= t < 10.4:
            continue
        if i%4 == 0 or i%16 in (7, 14):
            play(t, .34, 49, .53, 12, mode="kick")
        if i%4 == 2:
            play(t, .12, 1, .16, 40, mode="tick")
        if i%2:
            play(t, .065, 1, .065, 56, .22*sin(i), "tick")
        root = [146.83, 174.61, 130.81, 164.81, 146.83][i//16]
        if i%8 in (0, 3, 6):
            play(t, .56, root/2, .23, 6)
        if i%8 in (1, 4, 5, 7):
            note = root * [2, 3, 4, 5, 3, 2, 1.5, 3][i%8]
            play(t, .48, note, .106, 9, .25*sin(i))
            play(t+.3, .52, note, .036, 8, -.28*sin(i))
    for at, hz in ((.32, 490), (1.4, 740), (3.2, 660), (4.12, 294), (5.8, 880),
                   (7.8, 660), (8.0, 495), (8.6, 330), (12.6, 587), (12.8, 880), (13, 1174)):
        play(at, .074, 1, .29, 80, mode="tick")
        play(at, .7, hz, .21, 7)
    mix[-24000:] *= np.linspace(1, 0, 24000)[:, None]
    with wave.open(str(path), "wb") as w:
        w.setparams((2, 2, rate, 0, "NONE", "not compressed"))
        w.writeframes((np.tanh(mix*1.5)*30200).astype("<i2").tobytes())


def cover():
    img = Image.new("RGB", (1600, 640), INK)
    d = ImageDraw.Draw(img)
    mark(d, 89, 94, 61)
    mono(d, 176, 95, "VOICE  /  WINDOWS", MINT, 29)
    label(d, 74, 261, NAME, 199, MILK, "seguibl", limit=875)
    label(d, 85, 435, "Change your mind.", 74, MILK)
    label(d, 85, 519, "Mid-sentence.", 74, MINT)
    for i, c in enumerate([BLUE, ORANGE]):
        art = poster(i, c).resize((456, 567), Image.Resampling.LANCZOS)
        art = art.convert("RGBA").rotate(12-i*20, resample=Image.Resampling.BICUBIC, expand=True)
        img.paste(art, (875+133*i, 20-29*i), art)
    point(d, 1048, 364, 181)
    img.save(OUT/"cover.png")


if __name__ == "__main__":
    cover()
    with tempfile.TemporaryDirectory() as temp:
        audio = Path(temp)/"track.wav"
        sound(audio)
        args = ["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
                "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-i", str(audio),
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(OUT/"launch.mp4")]
        with subprocess.Popen(args, stdin=subprocess.PIPE) as encoder:
            for i in range(DURATION*FPS):
                encoder.stdin.write(render(i/FPS).tobytes())
        if encoder.returncode:
            raise SystemExit(encoder.returncode)
