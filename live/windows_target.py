"""One window chosen by the user or newly opened for the demo. No desktop capture in the client."""
import asyncio
import ctypes
import json
import os
import subprocess
from pathlib import Path
import time

ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
import win32gui as gui
import win32process
import win32ui
import cv2
import numpy as np
from PIL import Image

from openai_live import CLOCK, ms

ROOT = Path(__file__).resolve().parents[1]
EXE = Path(os.environ.get("ZURUF_EXE") or ROOT / "build" / "Zuruf.exe")   # Paket: engine\Zuruf.exe
APP_ALIAS = Path(os.environ["LOCALAPPDATA"]) / "Microsoft" / "WindowsApps" / "mspaint.exe"
# No inherited API keys, proxy settings or live switches in Chrome / Zuruf / ffmpeg.
ENV = {k:os.environ[k] for k in ("PATH","SYSTEMROOT","WINDIR","TEMP","TMP","LOCALAPPDATA","APPDATA",
                                   "USERPROFILE","PROGRAMFILES","PROGRAMFILES(X86)","COMSPEC") if k in os.environ}
HIDDEN = getattr(subprocess,"CREATE_NO_WINDOW",0)


class Stopped(Exception):
    """Fixed local messages only. Do not pass in window titles or provider bodies."""


def visible(kind):
    found=set()
    def visit(h,_):
        if gui.IsWindowVisible(h) and gui.GetClassName(h)==kind:
            found.add(h)
        return True
    gui.EnumWindows(visit,None)
    return found


def target_pid(h):
    return win32process.GetWindowThreadProcessId(h)[1]


class Window:
    def __init__(self,handle,kind,*,picked=False):
        self.h=handle
        self.pid=target_pid(handle)
        self.kind=kind
        self.picked=picked

    def valid(self,front=True):
        return (gui.IsWindow(self.h) and gui.IsWindowVisible(self.h) and not gui.IsIconic(self.h)
                and gui.GetClassName(self.h)==self.kind and target_pid(self.h)==self.pid
                and (not front or self.h==gui.GetForegroundWindow()))

    def require(self):
        if not self.valid():
            raise Stopped("Zielfenster oder Fokus gewechselt. Keine weiteren Eingaben.")

    async def activate(self):
        if gui.IsWindow(self.h) and gui.IsIconic(self.h) and target_pid(self.h)==self.pid and gui.GetClassName(self.h)==self.kind:
            gui.ShowWindow(self.h,9) # SW_RESTORE
        if not self.valid(False):
            raise Stopped("Das neue Fenster ist nicht sichtbar.")
        if not self.valid():
            try:
                gui.SetForegroundWindow(self.h)
            except Exception:
                pass
        if not self.valid():
            await asyncio.sleep(.12)
        self.require()

    def frame(self):
        # PrintWindow receives ONLY the new app HWND. No monitor, clipboard,
        # old Paint, private tabs or fallback to screen grabbing.
        self.require()
        if not self.picked and self.kind!="MSPaintApp" and not (self.kind=="Chrome_WidgetWin_1" and "password game" in gui.GetWindowText(self.h).lower()):
            raise Stopped("Kein neues Testfenster.")
        l,t,r,b=gui.GetWindowRect(self.h)
        w,h=r-l,b-t
        if w<120 or h<80 or w*h>18000000:
            raise Stopped("Fenstergröße ungeeignet.")
        dc=gui.GetWindowDC(self.h)
        src=win32ui.CreateDCFromHandle(dc)
        mem=src.CreateCompatibleDC()
        bitmap=win32ui.CreateBitmap()
        bitmap.CreateCompatibleBitmap(src,w,h)
        old=mem.SelectObject(bitmap)
        try:
            ok=ctypes.windll.user32.PrintWindow(ctypes.c_void_p(self.h),ctypes.c_void_p(mem.GetSafeHdc()),2)
            if not ok:
                raise Stopped("Fenster kann nicht sicher aufgenommen werden.")
            img=Image.frombytes("RGB",(w,h),bitmap.GetBitmapBits(True),"raw","BGRX",0,1)
        finally:
            mem.SelectObject(old)
            gui.DeleteObject(bitmap.GetHandle())
            mem.DeleteDC()
            src.DeleteDC()
            gui.ReleaseDC(self.h,dc)
        self.require()
        return img,(l,t,r,b)


async def open_paint():
    before=visible("MSPaintApp")
    t=CLOCK()
    if not APP_ALIAS.is_file():
        raise Stopped("Windows-App-Alias mspaint.exe fehlt.")
    subprocess.Popen([str(APP_ALIAS)],env=ENV,stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    for _ in range(110):
        diff=visible("MSPaintApp")-before
        if len(diff)==1:
            win=Window(diff.pop(),"MSPaintApp")
            await asyncio.sleep(.7)
            await win.activate()
            return win,ms(t)
        if diff:
            break
        await asyncio.sleep(.1)
    raise Stopped("Kein eindeutiges neues Paint-Fenster – bestehende Fenster nicht verwenden.")


def canvas(win,folder):
    img,rect=win.frame()
    # Find a genuinely blank work area (not a window edge or title bar).
    a=np.asarray(img)
    mask=cv2.inRange(a,(248,248,248),(255,255,255))
    count,labels,stats,_=cv2.connectedComponentsWithStats(mask,connectivity=8)
    candidates=[]
    for i in range(1,count):
        x,y,w,h,area=[int(v) for v in stats[i]]
        if w>325 and h>245 and y>=120 and area>=.995*w*h:
            candidates.append((area,x,y,w,h))
    if not candidates:
        print("Keine eindeutige Fläche. Fenster:",img.size,"weiße Rechtecke:",
              sorted([tuple(map(int,v)) for v in stats[1:]],key=lambda v:v[-1])[-4:],flush=True)
        raise Stopped("Kein frisches leeres Paint-Blatt erkannt.")
    _,x,y,w,h=max(candidates)
    if not np.all(mask[y+14:y+h-14,x+14:x+w-14]):
        raise Stopped("Zeichenbereich nicht leer.")
    client=(x+rect[0]+15,y+rect[1]+15,x+rect[0]+w-15,y+rect[1]+h-15)
    for xx in range(client[0],client[2],100):
        for yy in range(client[1],client[3],100):
            if gui.GetAncestor(gui.WindowFromPoint((xx,yy)),2)!=win.h:
                raise Stopped("Zeichenfläche verdeckt.")
    img.save(folder/"paint-vorher.png")
    return client,rect


def verify_paint(win,rect,strokes,folder):
    img,now=win.frame()
    if now!=rect:
        raise Stopped("Paint wurde verschoben.")
    img.save(folder/"paint-nachher.png")
    gray=cv2.cvtColor(np.asarray(img),cv2.COLOR_RGB2GRAY)
    hits=points=good=0
    for line in strokes:
        matched=0
        for sx,sy in line:
            x,y=sx-rect[0],sy-rect[1]
            matched+=int(gray[y-6:y+7,x-6:x+7].min()<170)
        hits+=matched
        good+=int(matched>=.65*len(line))
        points+=len(line)
    ratio=round(hits/max(1,points),4)
    return {"ink_ratio":ratio,"points":points,"strokes":len(strokes),"seen_strokes":good,
            "ok":ratio>=.88 and good>=len(strokes)*.9}


async def agent(win,profile,task,folder,handler,box=None):
    """Serve the real Swift ModelBackend over anonymous pipes. No key in the child."""
    win.require()
    if not EXE.is_file():
        raise Stopped("Bitte zuerst build.ps1 ausführen.")
    args=[str(EXE),"run","--backend","openai","--task",task,"--no-store","--mouse","fast",
          "--target-hwnd",str(win.h),"--target-pid",str(win.pid),"--target-profile",profile,
          "--preview-width","0","--width","3840"]
    if box:
        args+=["--paint-box",",".join(map(str,box))]
    logs=folder/("native-"+profile)
    env={**ENV,"ZURUF_LOG_DIR":str(logs)}
    proc=await asyncio.create_subprocess_exec(*args,env=env,cwd=ROOT,creationflags=HIDDEN,
              stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.STDOUT)
    stats={"profile":profile,"turns":0,"actions":0,"checked":False}
    start=CLOCK()
    try:
        while True:
            raw=await asyncio.wait_for(proc.stdout.readline(),42)
            if not raw:
                break
            line=raw.decode("utf-8","replace").strip()
            if line.startswith("Warnung: Eingabe-Hooks"):
                raise Stopped("Eingabeschutz nicht aktiv.")
            if line.startswith("ZURUF_OPENAI "):
                win.require()
                event=json.loads(line.split(" ",1)[1])
                n=stats["turns"]
                if event["turn"]!=n or event["profile"]!=profile or event["task"]!=task:
                    raise Stopped("Live-Protokoll verletzt.")
                if any(s not in ("ok","info") for s in event["results"]):
                    raise Stopped("Zuruf hat einen Eingabeschritt nicht bestätigt.")
                stats["actions"]+=event["results"].count("ok")
                stats["turns"]+=1
                reply=await handler(n,event)
                if reply.get("action") in ("verified","observed"):
                    stats["checked"]=True
                    stats["observed"]=reply["action"]=="observed"
                win.require()
                data=(json.dumps({"turn":n,**reply},separators=(",",":"),ensure_ascii=False)+"\n").encode()
                if len(data)>65536:
                    raise Stopped("Live-Antwort zu groß.")
                proc.stdin.write(data)
                await proc.stdin.drain()
            elif line.startswith("  #") and "Eingabe " in line:
                stats.setdefault("first_input_ms",ms(start))
            elif profile!="window" and line.startswith(("Ergebnis:","Start fehlgeschlagen:")):
                print("Zuruf",profile,line[:130] if "Ziel ist" not in line else "Zielwechsel",flush=True)
            elif "stale:" in line or "blocked:" in line or "error:" in line:
                print("Zuruf",profile,"Eingabeschritt abgelehnt",flush=True)
        stats.update(code=await proc.wait(),duration_ms=ms(start))
        if stats["code"]!=0 or not stats["checked"] or not (stats["actions"] or stats.get("observed")):
            raise Stopped("Keine bestätigte Aktion ("+str(stats["code"])+").")
        return stats
    finally:
        if not proc.stdin.is_closing():
            proc.stdin.close()
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(),3)
            except asyncio.TimeoutError:
                # Only this child we just started, never Paint or a user's browser.
                proc.terminate()
                await proc.wait()
