# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# Small helper for driving an Android phone over adb. Knows no app and no job.
# Reads the screen as a list of text and buttons (the phone's own description of what is showing),
# and can tap a listed item, swipe up or down, and type text. Nothing here decides anything.
import os, subprocess, re, sys, time
import xml.etree.ElementTree as ET

def adb(*args, timeout=30):
    r = subprocess.run(["adb"] + list(args), capture_output=True, timeout=timeout, creationflags=0x08000000 if os.name == "nt" else 0)
    return r.stdout.decode("utf-8", "replace"), r.returncode

def connected():
    out, _ = adb("devices")
    return any(l.strip().endswith("device") for l in out.splitlines()[1:])

def screen_size():
    out, _ = adb("shell", "wm", "size")
    m = re.search(r"(\d+)x(\d+)", out)
    return (int(m.group(1)), int(m.group(2))) if m else (1080, 2400)

def foreground():
    out, _ = adb("shell", "dumpsys", "window")
    m = re.search(r"mCurrentFocus=.*?\s([\w.]+)/", out)
    return m.group(1) if m else ""

def nodes(tries=3):
    """Everything on screen that has text, a label or can be tapped: [{text, desc, id, cls, tap, x, y, top, bottom}]."""
    for _ in range(tries):
        adb("shell", "uiautomator", "dump", "/sdcard/window_dump.xml")
        xml, code = adb("shell", "cat", "/sdcard/window_dump.xml")
        if code == 0 and xml.strip().startswith("<?xml"):
            break
        time.sleep(0.7)
    else:
        return []
    out = []
    for n in ET.fromstring(xml).iter("node"):
        a = n.attrib
        text, desc = a.get("text", ""), a.get("content-desc", "")
        tap = a.get("clickable") == "true"
        if not (text or desc or tap): continue
        m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", a.get("bounds", ""))
        if not m: continue
        x1, y1, x2, y2 = map(int, m.groups())
        if x2 <= x1 or y2 <= y1: continue
        out.append({"text": text, "desc": desc, "id": a.get("resource-id", "").split("/")[-1], "cls": a.get("class", "").split(".")[-1],
                    "tap": tap, "x": (x1 + x2) // 2, "y": (y1 + y2) // 2, "top": y1, "bottom": y2})
    return out

def label(n): return n["text"] or n["desc"]

def find(ns, words, exact=False, tappable=False):
    w = words.lower()
    for n in ns:
        l = label(n).lower()
        if (l == w if exact else w in l) and (n["tap"] or not tappable): return n
    return None

def tap(n): adb("shell", "input", "tap", str(n["x"]), str(n["y"])); time.sleep(0.8)

def swipe(y_from, y_to, ms=400):
    w, _ = screen_size()
    adb("shell", "input", "swipe", str(w // 2), str(y_from), str(w // 2), str(y_to), str(ms)); time.sleep(0.8)

def back(): adb("shell", "input", "keyevent", "4"); time.sleep(0.8)

def type_text(text):
    """Types one line of plain text. Control characters (a newline, a carriage return, NUL, tab and the like) are refused, not stripped:
    adb joins its arguments into one command line for the phone's shell, and a newline there would start a second command."""
    if not isinstance(text, str) or any(ord(c) < 32 or 0x7f <= ord(c) <= 0x9f for c in text):
        raise ValueError("type_text: the text has a control character or a line break; only one line of plain text can be typed")
    safe = text.replace("%", "%%").replace(" ", "%s")
    safe = re.sub(r"([\\\"'`$&|;<>()!?*~#])", r"\\\1", safe)
    out, code = adb("shell", "input", "text", safe)
    if code != 0: raise RuntimeError("type_text: adb failed (exit %s): %s" % (code, out.strip()[:200]))
    time.sleep(0.6)

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "show"
    if cmd == "show":
        cut = int(sys.argv[2]) if len(sys.argv) > 2 else 60
        print("connected:", connected(), "| app:", foreground(), "| size:", screen_size())
        for n in nodes():
            print("%4d %4d %s%-10s %-22s %s" % (n["x"], n["y"], "T " if n["tap"] else "  ", n["cls"][:10], n["id"][:22], label(n).replace("\n", " / ")[:cut]))
