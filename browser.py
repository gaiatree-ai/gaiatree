# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# GaiaTree: reads a web page through a real browser window of its own, so a page that needs the user's own sign-in can be read. Standard library only. Knows no site.
# The program starts (or finds) a Chromium browser (Microsoft Edge, then Google Chrome) with a profile folder of its own, so the user's everyday browser is never touched.
# It talks to that browser over the Chrome DevTools Protocol on 127.0.0.1 only. It never clicks, never types, never submits a form and never downloads a file:
# the only scripts it runs in a page are the constants below, and nothing that came from a card, a slot, a model or a page is ever run as script.
#   read_page(url, wait_seconds, scroll, max_chars, link_contains, max_links, settings, headless=False, allowed=None, find_after_text="", max_found=0) -> dict
# settings.json: "browser" ("auto", or a full path) and "browser_profile" (a folder; default %LOCALAPPDATA%\GaiaTree\browser, elsewhere ~/.gaiatree/browser).
import base64, collections, hashlib, http.client, json, os, re, socket, struct, subprocess, sys, time, urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 64 * 1024 * 1024        # the biggest WebSocket message taken
MAX_SITES = 20

class BrowserError(Exception):
    """the browser step cannot go on; the message is plain words for the user"""

# ---------- addresses and site grants
HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
HOST_RE = re.compile(r"^(?:%s\.)*%s$" % (HOST_LABEL, HOST_LABEL))
LOOPBACK = ("127.0.0.1", "localhost")

def _numeric_host(h):
    """a host that a browser would read as an IP address (decimal, octal, hex or short forms such as 127.1 or 2130706433)"""
    last = h.rsplit(".", 1)[-1]
    return bool(re.fullmatch(r"\d+|0x[0-9a-f]*", last))

def check_url(url):
    """-> (host, None) for an http or https address a browser may be sent, else (None, why in plain words). The host is lower case without a trailing dot."""
    if not isinstance(url, str) or not url.strip(): return None, "the address is empty"
    u = url.strip()
    if any(ord(c) <= 32 or 0x7f <= ord(c) <= 0x9f for c in u) or "\\" in u: return None, "the address has a space, a control character or a backslash"
    if not re.match(r"^https?://", u, re.I): return None, "only http:// and https:// addresses are read"
    try: p = urllib.parse.urlsplit(u)
    except ValueError: return None, "the address is not a valid web address"
    if p.scheme.lower() not in ("http", "https"): return None, "only http:// and https:// addresses are read"
    if "@" in p.netloc: return None, "an address with a user name in it is not read"
    try: port = p.port
    except ValueError: return None, "the port in the address is not valid"
    if port is not None and not 1 <= port <= 65535: return None, "the port in the address is not valid"
    h = (p.hostname or "").lower().rstrip(".")
    if not h or "[" in p.netloc or not HOST_RE.match(h) or len(h) > 253: return None, "the address has no usable site name"
    if _numeric_host(h) and h != "127.0.0.1": return None, "an address made of numbers is not read (only a site name is)"
    return h, None

def host_covered(host, sites):
    """is the host one of the granted sites or a subdomain of one? A name covers its subdomains; example.org.evil.test is not covered by example.org."""
    h = (host or "").lower().rstrip(".")
    for s in sites or ():
        if isinstance(s, str) and s and (h == s or h.endswith("." + s)): return True
    return False

def clean_sites(v):
    """-> (the sites, None) or (None, why). The grant allow.browser: host names such as example.org (a name covers its subdomains), lower case, no scheme, path, port, wildcard or
    address of numbers (127.0.0.1 and localhost are the exceptions, for tests), a name with a dot (or localhost), at most MAX_SITES, no repeats."""
    if v is None: return [], None
    if not isinstance(v, list): return None, "browser must be a list of site names."
    out = []
    for x in v:
        if not isinstance(x, str) or not x.strip(): return None, "browser must be a list of site names, each one text."
        s = x.strip()
        if s != s.lower(): return None, "The site name %s must be written in lower case." % json.dumps(s)
        if "://" in s or "/" in s or ":" in s or "@" in s or "*" in s or "?" in s or "#" in s or " " in s: return None, "The site name %s must be only a host name such as example.org (no http://, path, port or wildcard)." % json.dumps(s)
        if s in LOOPBACK: out.append(s); continue
        if not HOST_RE.match(s) or "." not in s or len(s) > 253 or _numeric_host(s) or s.endswith(".") or s.startswith("."): return None, "The site name %s is not a host name such as example.org." % json.dumps(s)
        out.append(s)
    out = list(dict.fromkeys(out))
    if len(out) > MAX_SITES: return None, "At most %d sites." % MAX_SITES
    return out, None

SWITCHES = {"read_only": True, "click_type": False, "submit": False, "sign_in": False}   # this version has one legal value for each; a missing switch means its locked value

def clean_browser(v):
    """-> (the grant {sites, read_only, click_type, submit, sign_in}, None) or (None, why). None or a missing key is the locked default. An unknown key, or a switch that is not its locked value, is refused."""
    if v is None: v = {}
    if not isinstance(v, dict): return None, "browser must be an object with the sites and the four switches."
    for k in v:
        if k != "sites" and k not in SWITCHES: return None, "browser has a setting called %s, which this version does not have." % json.dumps(str(k))
    sites, err = clean_sites(v.get("sites"))
    if err: return None, err
    for k, lock in SWITCHES.items():
        if k in v and v[k] is not lock:
            return None, "In this version the browser step only reads: %s must stay %s." % (k, "true" if lock else "false")
    return dict({"sites": sites}, **SWITCHES), None

def browser_grant(allow):
    """the grant a run or a step goes by: a job.json that is not valid grants nothing (a hand-edited file cannot claim more). -> (grant, problem or None)"""
    g, err = clean_browser((allow or {}).get("browser") if isinstance(allow, dict) else None)
    return (g, None) if g is not None else (dict({"sites": []}, **SWITCHES), err)

def narrow_browser(snap, cur):
    """what both the run's snapshot and the job's current grant allow: the sites both cover, and for each switch the more careful value"""
    s, _ = browser_grant({"browser": snap}); c, _ = browser_grant({"browser": cur})
    out = {"sites": narrow_sites(s["sites"], c["sites"])}
    out["read_only"] = s["read_only"] and c["read_only"]
    for k in ("click_type", "submit", "sign_in"): out[k] = s[k] and c[k]
    return out

def browser_text(g):
    """the grant in plain words, for the run's GRANTS line"""
    return "read only on %s" % sites_line((g or {}).get("sites")) if (g or {}).get("sites") else "none (no site is granted)"

def narrow_sites(snap, cur):
    """the sites both a run's snapshot and the job's current grant allow: a site the job no longer covers is gone, a site the run did not have is not added; a parent narrowed to a child keeps the child"""
    snap = [s for s in snap or () if isinstance(s, str) and s]; cur = [s for s in cur or () if isinstance(s, str) and s]
    out = []
    for s in snap:
        for c in cur:
            keep = s if host_covered(s, [c]) else c if host_covered(c, [s]) else None
            if keep is not None and keep not in out: out.append(keep)
    return out

def sites_line(sites): return ", ".join(sites) if sites else "none"

# ---------- cleaning what comes back
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")

def clean_text(text):
    """page text is data: control characters out, tabs to spaces, trailing spaces off, runs of blank lines to one"""
    t = CONTROL.sub("", str(text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ").replace(" ", " "))
    t = "\n".join(l.rstrip() for l in t.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", t).strip()

def cut_text(text, n):
    """cut to at most n characters, at a line end when there is one"""
    if len(text) <= n: return text
    c = text[:n]; i = c.rfind("\n")
    return (c[:i] if i > 0 else c).rstrip()

def pick_links(raw, link_contains, max_links, allowed=None):
    """raw: [[text, address], ...] -> [{text, href}]: only http(s) addresses on granted sites (when allowed is given), each once, only those holding link_contains, at most max_links"""
    out, seen = [], set(); need = (link_contains or "").lower()
    if max_links <= 0: return out
    for it in raw or []:
        if not (isinstance(it, (list, tuple)) and len(it) == 2 and isinstance(it[1], str)): continue
        href = it[1].strip(); host, why = check_url(href)
        if host is None or href in seen: continue
        if allowed is not None and not host_covered(host, allowed): continue
        if need and need not in href.lower(): continue
        text = re.sub(r"\s+", " ", CONTROL.sub(" ", str(it[0] or ""))).replace("|", "/").strip()[:100] or "(no text)"
        seen.add(href); out.append({"text": text, "href": href})
        if len(out) >= max_links: break
    return out

# ---------- finding the browser
def _env(n): return os.environ.get(n) or ""

def candidates():
    """[(display name, path)] in the order tried: Microsoft Edge, then Google Chrome"""
    out = []
    if os.name == "nt":
        for base in (_env("ProgramFiles(x86)"), _env("ProgramFiles"), _env("LOCALAPPDATA")):
            if base: out.append(("Microsoft Edge", os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe")))
        for base in (_env("ProgramFiles"), _env("ProgramFiles(x86)"), _env("LOCALAPPDATA")):
            if base: out.append(("Google Chrome", os.path.join(base, "Google", "Chrome", "Application", "chrome.exe")))
    elif sys.platform == "darwin":
        out += [("Microsoft Edge", "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"), ("Google Chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")]
    for exe in ("msedge", "microsoft-edge"):
        out.append(("Microsoft Edge", exe))
    for exe in ("google-chrome", "google-chrome-stable", "chrome"):
        out.append(("Google Chrome", exe))
    for exe in ("chromium", "chromium-browser"):
        out.append(("Chromium", exe))
    return out

def _which(exe):
    import shutil
    return shutil.which(exe)

def _name_of(path):
    b = os.path.basename(path).lower()
    return "Microsoft Edge" if "edge" in b else "Google Chrome" if "chrome" in b and "chromium" not in b else "Chromium" if "chromium" in b else os.path.basename(path)

def find_browser(settings=None):
    """-> {path, name} for the browser the web step uses, or None when there is none. settings["browser"]: "auto" (default) or a full path."""
    want = str((settings or {}).get("browser") or "auto").strip()
    if want.lower() != "auto":
        return {"path": want, "name": _name_of(want)} if os.path.isfile(want) else None
    for name, p in candidates():
        q = p if os.path.isabs(p) else _which(p)
        if q and os.path.isfile(q): return {"path": q, "name": name}
    return None

def browser_line(settings=None):
    """one plain line for the page: which browser the web step will use"""
    b = find_browser(settings)
    return "Browser for web pages: " + (b["name"] if b else "none found")

def profile_dir(settings=None):
    p = str((settings or {}).get("browser_profile") or "").strip()
    if not p:
        p = os.path.join(_env("LOCALAPPDATA"), "GaiaTree", "browser") if os.name == "nt" and _env("LOCALAPPDATA") else os.path.join(os.path.expanduser("~"), ".gaiatree", "browser")
    return os.path.abspath(os.path.expanduser(p))

def _inside(p, root):
    p, root = os.path.normcase(os.path.realpath(p)), os.path.normcase(os.path.realpath(root))
    return p == root or p.startswith(root.rstrip(os.sep) + os.sep)

# ---------- a small WebSocket client (RFC 6455), client side only
class WebSocket:
    """connect(host, port, path); send_text; recv_text. Frames from the client are masked; pings are answered; fragments are joined; a close ends it."""
    def __init__(self, host, port, path, timeout=10):
        self.sock = socket.create_connection((host, port), timeout=timeout); self.buf = b""; self.closed = False
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = ("GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (path, host, port, key))   # no Origin header: the browser refuses a page's origin
        self.sock.sendall(req.encode("ascii"))
        head = b""
        while b"\r\n\r\n" not in head:
            c = self.sock.recv(4096)
            if not c: raise BrowserError("the browser closed the connection before the handshake finished")
            head += c
            if len(head) > 65536: raise BrowserError("the browser's handshake answer is too long")
        head, _, self.buf = head.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        if len(lines[0].split()) < 2 or lines[0].split()[1] != "101": raise BrowserError("the browser refused the connection (%s)" % lines[0][:80])
        hd = {l.split(":", 1)[0].strip().lower(): l.split(":", 1)[1].strip() for l in lines[1:] if ":" in l}
        want = base64.b64encode(hashlib.sha1((key + GUID).encode("ascii"), usedforsecurity=False).digest()).decode("ascii")
        if hd.get("sec-websocket-accept") != want: raise BrowserError("the browser's handshake answer was not the expected one")
    def _read(self, n, deadline):
        while len(self.buf) < n:
            left = deadline - time.monotonic()
            if left <= 0: raise socket.timeout("timed out")
            self.sock.settimeout(left)
            c = self.sock.recv(65536)
            if not c: self.closed = True; raise ConnectionError("the browser closed the connection")
            self.buf += c
        out, self.buf = self.buf[:n], self.buf[n:]
        return out
    def _frame(self, opcode, payload, fin=True):
        b0 = (0x80 if fin else 0) | opcode; n = len(payload); mask = os.urandom(4)
        if n < 126: head = struct.pack("!BB", b0, 0x80 | n)
        elif n < 65536: head = struct.pack("!BBH", b0, 0x80 | 126, n)
        else: head = struct.pack("!BBQ", b0, 0x80 | 127, n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload)) if n < 4096 else _mask_big(payload, mask)
        return head + mask + masked
    def send_text(self, text): self.sock.settimeout(30); self.sock.sendall(self._frame(1, text.encode("utf-8")))
    def recv_text(self, timeout=15):
        """the next text message (fragments joined); raises socket.timeout when none comes in time, ConnectionError when the browser closes"""
        deadline = time.monotonic() + timeout; parts = []; total = 0
        while True:
            b0, b1 = self._read(2, deadline); fin, op = bool(b0 & 0x80), b0 & 0x0f; masked, n = bool(b1 & 0x80), b1 & 0x7f
            if n == 126: n = struct.unpack("!H", self._read(2, deadline))[0]
            elif n == 127: n = struct.unpack("!Q", self._read(8, deadline))[0]
            if n > MAX_MESSAGE or total + n > MAX_MESSAGE: raise BrowserError("the browser sent a message that is too large")
            mk = self._read(4, deadline) if masked else None
            data = self._read(n, deadline) if n else b""
            if mk: data = _mask_big(data, mk)
            if op == 9: self.sock.sendall(self._frame(10, data)); continue   # ping: answer with the same bytes
            if op == 10: continue
            if op == 8:
                try: self.sock.sendall(self._frame(8, data[:2]))
                except OSError: pass
                self.closed = True; raise ConnectionError("the browser closed the connection")
            if op in (1, 2, 0):
                if op != 0 and parts: raise BrowserError("the browser sent a broken message")
                parts.append(data); total += len(data)
                if fin: return b"".join(parts).decode("utf-8", "replace")
                continue
            raise BrowserError("the browser sent a frame this program does not know")
    def close(self):
        try:
            if not self.closed: self.sock.sendall(self._frame(8, struct.pack("!H", 1000)))
        except OSError: pass
        try: self.sock.close()
        except OSError: pass
        self.closed = True

def _mask_big(data, mask):
    """data XOR the repeating 4-byte mask, fast for large payloads"""
    n = len(data)
    if not n: return b""
    full = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(full, "big")).to_bytes(n, "big")

class CDP:
    """one page's DevTools connection: commands by id, events kept in a queue"""
    def __init__(self, ws): self.ws = ws; self.n = 0; self.events = collections.deque()
    def pump(self, timeout):
        """reads one message; a response comes back as is, an event is queued. Returns the message or None on timeout."""
        try: m = json.loads(self.ws.recv_text(timeout))
        except socket.timeout: return None
        if not isinstance(m, dict): return None
        if "id" not in m:
            if m.get("method") == "Page.javascriptDialogOpening":   # a page's alert, confirm or prompt would hold everything up: it is dismissed (never accepted), nothing is typed into it
                self.n += 1; self.ws.send_text(json.dumps({"id": self.n, "method": "Page.handleJavaScriptDialog", "params": {"accept": False}}))
            self.events.append(m)
        return m
    def call(self, method, params=None, timeout=15):
        self.n += 1; i = self.n
        self.ws.send_text(json.dumps({"id": i, "method": method, "params": params or {}}))
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0: raise BrowserError("the browser did not answer %s in time" % method)
            m = self.pump(left)
            if m and m.get("id") == i:
                if "error" in m: raise BrowserError("the browser refused %s (%s)" % (method, str((m["error"] or {}).get("message"))[:120]))
                return m.get("result") or {}

# ---------- the browser process
_STARTED = {}      # profile folder -> the process this program started

def _http(port, method, path, timeout=5):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        c.request(method, path); r = c.getresponse(); body = r.read()
        if r.status != 200: raise BrowserError("the browser's control port answered %s" % r.status)
        return body
    finally: c.close()

def _active_port(profile):
    """(port, ws path) from the DevToolsActivePort file of the profile, or None"""
    try:
        with open(os.path.join(profile, "DevToolsActivePort"), encoding="ascii", errors="replace") as f: ls = f.read().split("\n")
        port = int(ls[0].strip())
        return (port, ls[1].strip() if len(ls) > 1 else "") if 0 < port < 65536 else None
    except (OSError, ValueError): return None

def _answers(port):
    try:
        j = json.loads(_http(port, "GET", "/json/version", timeout=3).decode("utf-8", "replace"))
        return j if isinstance(j, dict) and "Browser" in j else None
    except (OSError, ValueError, BrowserError, http.client.HTTPException): return None

def ensure_browser(settings, headless=False):
    """-> (port, started): the port of a browser with the program's own profile, started now or already running from an earlier run"""
    prof = profile_dir(settings)
    if _inside(prof, HERE): raise BrowserError("the browser profile folder must not be inside the program folder (%s)" % prof)
    ap = _active_port(prof)
    if ap and _answers(ap[0]): return ap[0], False
    b = find_browser(settings)
    if not b:
        w = str((settings or {}).get("browser") or "auto").strip()
        raise BrowserError("no browser was found for reading web pages" + ("" if w.lower() == "auto" else " (the browser set in settings.json, %s, is not there)" % w) + ". Install Microsoft Edge or Google Chrome, or set \"browser\" in settings.json to the full path of one.")
    os.makedirs(prof, exist_ok=True)
    try: os.remove(os.path.join(prof, "DevToolsActivePort"))
    except OSError: pass
    cmd = [b["path"], "--remote-debugging-port=0", "--user-data-dir=" + prof, "--no-first-run", "--no-default-browser-check"] + (["--headless=new"] if headless else []) + ["about:blank"]
    kw = {"creationflags": 0x00000008 | 0x00000200} if os.name == "nt" else {"start_new_session": True}   # the window outlives this process
    try: proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
    except OSError as e: raise BrowserError("the browser did not start (%s)" % e)
    _STARTED[prof] = proc
    t0 = time.monotonic()
    while time.monotonic() - t0 < 25:
        ap = _active_port(prof)
        if ap and _answers(ap[0]): return ap[0], True
        if proc.poll() not in (None, 0) and not _active_port(prof):   # (a launcher that hands the work to another process of the browser ends with 0: keep waiting for the port file)
            raise BrowserError("the browser did not start (it closed at once; if the same profile folder is open in another browser window, close that window)")
        time.sleep(0.2)
    raise BrowserError("the browser did not start in time")

def shutdown(settings):
    """closes the browser of the program's own profile (a headless one started for a test): asks it to close, then ends the process this program started"""
    prof = profile_dir(settings); ap = _active_port(prof)
    if ap:
        v = _answers(ap[0])
        if v and v.get("webSocketDebuggerUrl"):
            try:
                u = urllib.parse.urlsplit(v["webSocketDebuggerUrl"]); ws = WebSocket("127.0.0.1", ap[0], u.path, timeout=5)
                try: ws.send_text(json.dumps({"id": 1, "method": "Browser.close"}))
                finally: ws.close()
            except (OSError, BrowserError, ConnectionError): pass
    proc = _STARTED.pop(prof, None)
    if proc is not None:
        try: proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            if os.name == "nt": subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, creationflags=0x08000000)
            else: proc.kill()
            try: proc.wait(timeout=10)
            except Exception: pass

def open_window(settings, headless=False):
    """starts the browser window (or brings the running one forward) on a blank page, so the user can sign in to his sites. Opens about:blank only."""
    port, started = ensure_browser(settings, headless)
    if not started:
        try:
            t = json.loads(_http(port, "PUT", "/json/new?about:blank").decode("utf-8", "replace"))
            if isinstance(t, dict) and t.get("id"): _http(port, "GET", "/json/activate/" + urllib.parse.quote(str(t["id"]), safe=""))
        except (OSError, ValueError, BrowserError, http.client.HTTPException): pass
    return find_browser(settings) or {"name": "the browser", "path": ""}

# ---------- the scripts: constants, nothing else is ever evaluated in a page
# Every one of them is run in the program's own context of the page (_own_world), never in the page's own, so nothing a page defines is ever called by the reader.
JS_STATE = "document.readyState"
JS_ALIVE = "1"
JS_SCROLL = "window.scrollTo(0, document.body ? document.body.scrollHeight : 0), 1"
JS_READ = ("(function () { var b = document.body; var out = { url: location.href, title: document.title || '', text: b ? String(b.innerText || '').slice(0, 2000000) : '', "
           "password: (function () { var p = document.querySelectorAll('input[type=password]'); for (var i = 0; i < p.length && i < 50; i++) { var e = p[i]; var r = e.getBoundingClientRect(); "
           "var ok = r.width > 1 && r.height > 1 && r.right + window.scrollX > 0 && r.bottom + window.scrollY > 0; "
           "if (ok && typeof e.checkVisibility === 'function') { ok = e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }); } "
           "else if (ok) { var cs = getComputedStyle(e); ok = cs.visibility !== 'hidden' && cs.display !== 'none'; } if (ok) { return true; } } return false; })(), "   # (a password field the page SHOWS: one kept hidden in the page, as many sites keep a sign-in box, does not make the page a sign-in page)
           "links: [] }; var a = document.querySelectorAll('a[href]'); "
           "for (var i = 0; i < a.length && i < 3000; i++) { out.links.push([String(a[i].innerText || a[i].textContent || '').trim().slice(0, 300), String(a[i].href)]); } "
           "return JSON.stringify(out); })()")

JS_SOURCE = "String(document.documentElement ? document.documentElement.outerHTML : '').slice(0, 6000000)"   # the page's markup, for find_after: read, never run

FOUND_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.~-")
FIND_MIN, FIND_MAX, FOUND_MAX_LEN = 4, 80, 120

def find_after(source, mark, most):
    """the short values that stand right after the exact text `mark` in a page's markup, each once, in page order, at most `most`.
    A value is the run of letters, digits and _ . ~ - that follows (at most 120 of them), so it can never be an address, a script or a sentence.
    The search is a plain text search: no pattern from a card is ever run."""
    out, seen = [], set(); s = str(source or ""); mark = str(mark or "")
    if most <= 0 or not FIND_MIN <= len(mark) <= FIND_MAX: return out
    i = s.find(mark)
    while i >= 0 and len(out) < most:
        j = i + len(mark); k = j
        while k < len(s) and k - j < FOUND_MAX_LEN and s[k] in FOUND_CHARS: k += 1
        tok = s[j:k]
        if tok and tok not in seen: seen.add(tok); out.append(tok)
        i = s.find(mark, max(k, i + 1))
    return out

def clean_found(lines, most):
    """values from a test's sample file, held to the same form as find_after gives"""
    out, seen = [], set()
    for l in lines or []:
        t = str(l).strip()
        if t and len(t) <= FOUND_MAX_LEN and all(c in FOUND_CHARS for c in t) and t not in seen and len(out) < most: seen.add(t); out.append(t)
    return out

def _eval(cdp, expr, timeout=15, context=None):
    p = {"expression": expr, "returnByValue": True, "awaitPromise": False}
    if isinstance(context, str): p["uniqueContextId"] = context   # the browser's own unique name of one context: never given out a second time, not by another browser process either
    elif context is not None: p["contextId"] = context
    r = cdp.call("Runtime.evaluate", p, timeout)
    if r.get("exceptionDetails"): raise BrowserError("the page could not be read")
    return (r.get("result") or {}).get("value")

def _own_world(cdp):
    """a script context of the program's own in the page's main frame: the page's scripts cannot reach it or change the built-in functions in it,
    so what JS_READ reports (the address above all) is what the browser has, not what the page says"""
    try:
        fid = cdp.call("Page.getFrameTree")["frameTree"]["frame"]["id"]
        ctx = cdp.call("Page.createIsolatedWorld", {"frameId": fid, "worldName": "reader"}).get("executionContextId")
    except (KeyError, TypeError): ctx = None
    if not isinstance(ctx, int): raise BrowserError("the page could not be read")
    return ctx

def _checked_world(cdp):
    """the program's own context like _own_world, but named by the unique name the browser gives it. A context NUMBER can be given out again by another
    browser process once the page has moved to another site; the unique name cannot. So a script sent to this name runs in the document the context was
    made in, or not at all. The name comes from the browser's own notice about the context (the run-time notices are on only for this moment)."""
    names = {}
    def take():
        keep = collections.deque()
        while cdp.events:
            e = cdp.events.popleft(); m = str(e.get("method") or ""); q = e.get("params") or {}
            if m == "Runtime.executionContextCreated":
                d = q.get("context") or {}; names[d.get("id")] = (d.get("uniqueId"), d.get("name"), (d.get("auxData") or {}).get("frameId"))
            elif m == "Runtime.executionContextDestroyed":
                names.pop(q.get("executionContextId"), None)
                for k in [k for k, v in names.items() if v[0] == q.get("executionContextUniqueId")]: names.pop(k, None)
            elif m == "Runtime.executionContextsCleared": names.clear()
            elif not m.startswith("Runtime."): keep.append(e)
        cdp.events.extend(keep)
    got = None
    cdp.call("Runtime.enable")
    try:
        try:
            fid = cdp.call("Page.getFrameTree")["frameTree"]["frame"]["id"]
            ctx = cdp.call("Page.createIsolatedWorld", {"frameId": fid, "worldName": "reader"}).get("executionContextId")
        except (KeyError, TypeError): ctx = None
        if not isinstance(ctx, int): raise BrowserError("the page could not be read")
        until = time.monotonic() + 2
        while True:
            take(); got = names.get(ctx)   # (the last notice for this number: the context that was just made)
            if got or time.monotonic() >= until: break
            cdp.pump(0.2)
    finally:
        try: cdp.call("Runtime.disable")
        except BrowserError: pass
        take()
    if not got or not isinstance(got[0], str) or not got[0] or got[1] != "reader" or got[2] != fid: raise BrowserError("the page could not be read")
    return got[0]

def _no_downloads(port):
    """tells the browser itself (not one page) to refuse every file a page offers to save; -> the open connection, kept until the read is over.
    A browser that will not take the command stops the read: a page is not opened when a file could land on the disk."""
    v = _answers(port) or {}
    u = urllib.parse.urlsplit(str(v.get("webSocketDebuggerUrl") or ""))
    if u.scheme != "ws" or (u.hostname or "") not in ("127.0.0.1", "localhost") or u.port != port: raise BrowserError("the browser gave a control address that is not its own")
    bws = WebSocket("127.0.0.1", port, u.path, timeout=10); bc = CDP(bws)
    try: bc.call("Browser.setDownloadBehavior", {"behavior": "deny", "eventsEnabled": True}, timeout=10)
    except BrowserError:
        bws.close(); raise BrowserError("the browser would not turn off saving files, so the page was not opened")
    return bc

def _downloads_settled(bc, seconds=3.0):
    """the refusal lasts only while its connection is open, and the browser refuses a file a moment after the page load is called off: wait until every file
    it announced is refused (or the time is up) before the connection is closed"""
    began = set(); t_end = time.monotonic() + seconds; quiet = time.monotonic() + 0.6
    while time.monotonic() < min(t_end, quiet if not began else t_end):
        try: bc.pump(0.2)
        except (OSError, ConnectionError, BrowserError): return
        while bc.events:
            e = bc.events.popleft(); p = e.get("params") or {}
            if e.get("method") == "Browser.downloadWillBegin": began.add(p.get("guid"))
            elif e.get("method") == "Browser.downloadProgress" and p.get("state") in ("canceled", "completed"): began.discard(p.get("guid")); quiet = time.monotonic() + 0.3

def read_page(url, wait_seconds=20, scroll=0, max_chars=6000, link_contains="", max_links=0, settings=None, headless=False, allowed=None, find_after_text="", max_found=0):
    """opens url in a tab of its own, waits for it to load, scrolls down `scroll` times, reads its visible text and links, closes the tab.
    -> {final_url, title, text, links: [{text, href}], has_password_field, http_status}. allowed: the granted sites (None: no check here).
    When the address asked for, or the final address, is on a site that is not granted, nothing is read and the result is {not_allowed: site, final_url}.
    Raises BrowserError, with plain words, when there is no browser, it does not start, the address is not allowed to be read at all or the page does not load in time."""
    settings = settings or {}
    host, why = check_url(url)
    if host is None: raise BrowserError("the address cannot be read: %s" % why)
    if allowed is not None and not host_covered(host, allowed): return {"not_allowed": host, "final_url": url}
    port, _ = ensure_browser(settings, headless)
    try: tab = json.loads(_http(port, "PUT", "/json/new?about:blank").decode("utf-8", "replace"))
    except (OSError, ValueError, BrowserError, http.client.HTTPException) as e: raise BrowserError("the browser would not open a tab (%s)" % e)
    tid = str(tab.get("id") or ""); wsu = urllib.parse.urlsplit(str(tab.get("webSocketDebuggerUrl") or ""))
    if not tid or wsu.scheme != "ws" or (wsu.hostname or "") not in ("127.0.0.1", "localhost") or wsu.port != port:
        raise BrowserError("the browser gave a tab address that is not its own")
    ws = None; bc = None; aborted = False
    try:
        ws = WebSocket("127.0.0.1", port, wsu.path, timeout=10); c = CDP(ws)
        c.call("Page.enable"); c.call("Network.enable")
        bc = _no_downloads(port)   # a page that answers with a file to save: nothing is saved while this read lasts
        t0 = time.monotonic(); deadline = t0 + max(1, wait_seconds)
        try: nav = c.call("Page.navigate", {"url": url}, timeout=max(1, wait_seconds))
        except BrowserError as e:
            if "in time" in str(e): raise BrowserError("the page did not load within %d seconds" % wait_seconds)
            raise
        if nav.get("errorText"):
            aborted = True; raise BrowserError("the page did not load (%s)" % nav["errorText"])
        loaded = False; status = None
        while time.monotonic() < deadline:
            m = c.pump(min(0.5, max(0.05, deadline - time.monotonic())))
            while c.events:
                e = c.events.popleft(); p = e.get("params") or {}
                if e.get("method") == "Page.loadEventFired": loaded = True
                elif e.get("method") == "Network.responseReceived" and p.get("type") == "Document" and p.get("requestId") == p.get("loaderId"):
                    status = (p.get("response") or {}).get("status")
                elif e.get("method") == "Network.loadingFailed" and p.get("type") == "Document" and not p.get("canceled") and p.get("requestId") == p.get("loaderId"):
                    raise BrowserError("the page did not load (%s)" % (p.get("errorText") or "the browser could not reach it"))
            if loaded:
                try: done = _eval(c, JS_STATE, context=_own_world(c)) == "complete"
                except BrowserError: done = False   # (the page moved on while it was asked: ask again)
                if done: break
                time.sleep(0.2)
        else:
            raise BrowserError("the page did not load within %d seconds" % wait_seconds)
        # The check is tied to the very document that is then scrolled and read. One context is made in that document and held by the unique name the
        # browser gives it (_checked_world), then the browser is asked where the page is (its own answer, not a script's) and that address is checked.
        # A context dies when its page moves to another document, and its unique name is never given out again, so if the context still answers after
        # the check, the checked address is the address of the context's document; every later script is sent to this same name, and a page that
        # moves on afterwards makes them fail (nothing is scrolled or read on the new document, whichever browser process it lands in).
        MOVED = "the page moved to another address while it was being read"
        ctx = None
        for _try in range(3):
            try: w = _checked_world(c)
            except BrowserError: time.sleep(0.3); continue   # (the page was moving while the context was made: make it again)
            try: here = str(c.call("Page.getFrameTree")["frameTree"]["frame"].get("url") or "")
            except (KeyError, TypeError): raise BrowserError("the page could not be read")
            hh, why = check_url(here)
            if hh is None: raise BrowserError("the page ended on an address that cannot be read (%s)" % why)
            if allowed is not None and not host_covered(hh, allowed): return {"not_allowed": hh, "final_url": here}
            try:
                if _eval(c, JS_ALIVE, context=w) == 1: ctx = w; break
            except BrowserError: pass   # the page moved between the two questions: ask both again
            time.sleep(0.3)
        if ctx is None: raise BrowserError(MOVED)
        try:
            for _ in range(max(0, int(scroll))):
                _eval(c, JS_SCROLL, context=ctx); time.sleep(0.7)   # in the program's own context: a function the page put in place of the built-in one is not called
            raw = _eval(c, JS_READ, timeout=30, context=ctx)
            source = _eval(c, JS_SOURCE, timeout=30, context=ctx) if find_after_text and int(max_found) > 0 else ""   # the same context, so the same document as the text
        except BrowserError: raise BrowserError(MOVED)
        try: d = json.loads(raw)
        except (TypeError, ValueError): raise BrowserError("the page could not be read")
        final = str(d.get("url") or "")
        fh, why = check_url(final)
        if fh is None: raise BrowserError("the page ended on an address that cannot be read (%s)" % why)
        if allowed is not None and not host_covered(fh, allowed): return {"not_allowed": fh, "final_url": final}
        text = cut_text(clean_text(d.get("text")), max(1, int(max_chars)))
        return {"final_url": final, "title": clean_text(d.get("title")).replace("\n", " ")[:300], "text": text,
                "links": pick_links(d.get("links"), link_contains, int(max_links), allowed), "has_password_field": bool(d.get("password")), "http_status": status,
                "found": find_after(source, find_after_text, int(max_found))}
    except (ConnectionError, OSError) as e:
        raise BrowserError("the connection to the browser broke (%s)" % e)
    finally:
        if ws is not None: ws.close()
        try: _http(port, "GET", "/json/close/" + urllib.parse.quote(tid, safe=""), timeout=3)   # the tab first, so its scripts stop; then the refusal of saved files is let go
        except Exception: pass
        if bc is not None:
            if aborted: _downloads_settled(bc)
            bc.ws.close()
