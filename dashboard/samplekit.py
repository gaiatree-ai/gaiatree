# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 GaiaMP Holdings LLC
# GaiaTree sample files: made-up input files for a tool step's tests. Stdlib only, knows no job.
#   save_sample: builds a real .xlsx (sheets of rows of cells) or .docx (paragraphs) with zipfile + XML, or saves text. Used by the builder's save_sample tool.
#   read_text:   reads a sample file back as plain text (.xlsx -> cells, .docx -> paragraphs, anything else -> its text), capped. Used by the test writer's read_sample tool.
# A sample lives in <job>\samples\<card id>\<file>. Samples hold made-up data only.
import io, os, re, time, zipfile
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

def replace_file(tmp, path):
    """os.replace, tried again for a moment when Windows refuses it because another program has the file open (a sync client, antivirus, the search indexer)"""
    for k in range(40):
        try: return os.replace(tmp, path)
        except PermissionError:
            if k == 39: raise
            time.sleep(0.02 * (k + 1))

TEXT_EXT = {".txt", ".csv", ".tsv", ".json", ".md", ".xml", ".html", ".htm", ".log", ".ini", ".cfg", ".yaml", ".yml", ".ics", ".eml"}
BIN_EXT = {".xlsx", ".docx"}
CARD_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,60}$")
MAX_TEXT = 1024 * 1024        # bytes of one text sample
MAX_ROWS, MAX_COLS = 2000, 60
MAX_FILES = 40                # files per card
READ_CAP = 20000              # characters a reader returns

class SampleError(Exception): pass

def sane_rel(p):
    """a file name inside a sample folder, with / as the separator -> the clean text, or raises SampleError. No escape: no .., no drive, no absolute path, no odd names."""
    if not isinstance(p, str) or not p.strip(): raise SampleError("Give the file's name (a path inside the card's sample folder).")
    s = p.strip().replace("\\", "/")
    if len(s) > 120: raise SampleError("The file name is too long.")
    if any(ord(c) < 32 for c in s): raise SampleError("A file name with control characters is refused.")
    if s.startswith("/") or re.match(r"^[A-Za-z]:", s) or s.startswith("~") or "%" in s: raise SampleError("Give a name inside the sample folder, not an absolute path.")
    parts = s.split("/")
    for x in parts:
        if x in ("", ".", ".."): raise SampleError("The file name may not hold empty parts, . or ..")
        if x.endswith(".") or x.endswith(" "): raise SampleError("A name that ends in a dot or a space is refused (Windows drops them).")
        if re.search(r'[<>:"|?*]', x): raise SampleError("A file name with any of < > : \" | ? * is refused.")
        stem = x.lower().split(".")[0]
        if stem in ("con", "prn", "aux", "nul") or re.match(r"^(com|lpt)[0-9]$", stem): raise SampleError("That is a reserved Windows name.")
    return "/".join(parts)

def check_card_id(cid):
    if not isinstance(cid, str) or not CARD_ID.match(cid) or cid.endswith("."): raise SampleError("The card id %s cannot be used as a folder name." % repr(cid)[:40])
    return cid

def sample_dir(job_dir, cid): return os.path.join(job_dir, "samples", check_card_id(cid))

def resolve(job_dir, cid, rel):
    """the real path of a sample file; raises SampleError when it would leave the card's sample folder"""
    rel = sane_rel(rel); base = os.path.normcase(os.path.realpath(sample_dir(job_dir, cid)))
    jroot = os.path.normcase(os.path.realpath(job_dir)); want = os.path.normcase(os.path.join(jroot, "samples", cid))
    if base != want: raise SampleError("The sample folder of this card is a link to somewhere else, so it is refused.")   # a folder that points outside would become the trusted base
    p = os.path.normcase(os.path.realpath(os.path.join(base, *rel.split("/"))))
    if p != base and not p.startswith(base.rstrip(os.sep) + os.sep): raise SampleError("That path leaves the card's sample folder.")
    return os.path.join(sample_dir(job_dir, cid), *rel.split("/")), rel

# ---------- building files
def _col(n):
    s = ""
    while True:
        n, r = divmod(n, 26); s = chr(65 + r) + s
        if n == 0: return s
        n -= 1

def _xml(s): return escape(str(s), {'"': "&quot;"})

def _xml_ok(c):
    o = ord(c)
    return c in "\t\n\r" or 0x20 <= o <= 0xD7FF or 0xE000 <= o <= 0xFFFD or 0x10000 <= o <= 0x10FFFF

def _clean_text(s, where="the text"):
    """the text itself when XML can hold every character in it; otherwise a plain refusal (a NUL, a control character, a lone surrogate, U+FFFE or U+FFFF cannot be written in XML)"""
    s = str(s)
    bad = next((c for c in s if not _xml_ok(c)), None)
    if bad is not None: raise SampleError("%s holds the character U+%04X, which a spreadsheet or Word file cannot hold." % (where, ord(bad)))
    return s

def build_xlsx(sheets):
    """sheets: [{"name": text, "rows": [[cell, ...], ...]}]; a cell is text, a number, true/false or null. -> bytes of a real .xlsx"""
    if not isinstance(sheets, list) or not sheets: raise SampleError("An .xlsx needs sheets: [{name, rows: [[cell, ...], ...]}].")
    strings, index, sheet_xml, names = [], {}, [], []
    for n, sh in enumerate(sheets, 1):
        if not isinstance(sh, dict) or not isinstance(sh.get("rows"), list): raise SampleError("Sheet %d needs name and rows." % n)
        nm = re.sub(r"[\[\]:*?/\\]", " ", _clean_text(sh.get("name") or "Sheet%d" % n, "A sheet name")).strip()[:31] or "Sheet%d" % n
        if nm.lower() in [x.lower() for x in names]: raise SampleError("Two sheets are called %s." % nm)
        names.append(nm); rows = sh["rows"]
        if len(rows) > MAX_ROWS: raise SampleError("A sample sheet may have at most %d rows." % MAX_ROWS)
        out = []
        for r, row in enumerate(rows, 1):
            if not isinstance(row, list): raise SampleError("Every row is a list of cells (sheet %s, row %d)." % (nm, r))
            if len(row) > MAX_COLS: raise SampleError("A sample row may have at most %d cells." % MAX_COLS)
            cells = []
            for c, v in enumerate(row, 1):
                ref = "%s%d" % (_col(c - 1), r)
                if v is None or v == "": continue
                if isinstance(v, bool): cells.append('<c r="%s" t="b"><v>%d</v></c>' % (ref, 1 if v else 0))
                elif isinstance(v, (int, float)):
                    if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))): raise SampleError("A cell holds a number that is not finite (%s)." % v)
                    cells.append('<c r="%s"><v>%s</v></c>' % (ref, repr(v)))
                else:
                    t = _clean_text(v, "A cell")
                    if t not in index: index[t] = len(strings); strings.append(t)
                    cells.append('<c r="%s" t="s"><v>%d</v></c>' % (ref, index[t]))
            out.append('<row r="%d">%s</row>' % (r, "".join(cells)))
        sheet_xml.append('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>%s</sheetData></worksheet>' % "".join(out))
    n_sh = len(sheet_xml)
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
          + "".join('<Override PartName="/xl/worksheets/sheet%d.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>' % i for i in range(1, n_sh + 1)) +
          '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
          '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
    wb = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
          + "".join('<sheet name="%s" sheetId="%d" r:id="rId%d"/>' % (_xml(nm), i, i) for i, nm in enumerate(names, 1)) + '</sheets></workbook>')
    wbr = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
           + "".join('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet%d.xml"/>' % (i, i) for i in range(1, n_sh + 1))
           + '<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>' % (n_sh + 1)
           + '<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>' % (n_sh + 2))
    ss = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="%d" uniqueCount="%d">%s</sst>'
          % (len(strings), len(strings), "".join('<si><t xml:space="preserve">%s</t></si>' % _xml(s) for s in strings)))
    st = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
          '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
          '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/></cellXfs></styleSheet>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct); z.writestr("_rels/.rels", rels); z.writestr("xl/workbook.xml", wb); z.writestr("xl/_rels/workbook.xml.rels", wbr)
        for i, x in enumerate(sheet_xml, 1): z.writestr("xl/worksheets/sheet%d.xml" % i, x)
        z.writestr("xl/sharedStrings.xml", ss); z.writestr("xl/styles.xml", st)
    return buf.getvalue()

def build_docx(paragraphs):
    """paragraphs: [text, ...] -> bytes of a real .docx"""
    if not isinstance(paragraphs, list) or not paragraphs or not all(isinstance(p, str) for p in paragraphs): raise SampleError("A .docx needs paragraphs: a list of text.")
    if len(paragraphs) > MAX_ROWS: raise SampleError("A sample document may have at most %d paragraphs." % MAX_ROWS)
    body = "".join('<w:p><w:r><w:t xml:space="preserve">%s</w:t></w:r></w:p>' % _xml(_clean_text(p, "A paragraph")) for p in paragraphs)
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>%s</w:body></w:document>' % body)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct); z.writestr("_rels/.rels", rels); z.writestr("word/document.xml", doc)
    return buf.getvalue()

def save_sample(job_dir, cid, rel, kind=None, text=None, sheets=None, paragraphs=None):
    """writes one sample file -> {"file": rel, "bytes": n}; raises SampleError with a plain sentence"""
    path, rel = resolve(job_dir, cid, rel); ext = os.path.splitext(rel)[1].lower()
    kind = kind or ("xlsx" if ext == ".xlsx" else "docx" if ext == ".docx" else "text")
    if kind not in ("xlsx", "docx", "text"): raise SampleError("kind is xlsx, docx or text.")
    if kind == "xlsx": data = build_xlsx(sheets); want = ".xlsx"
    elif kind == "docx": data = build_docx(paragraphs); want = ".docx"
    else:
        if not isinstance(text, str): raise SampleError("A text sample needs text.")
        data = text.encode("utf-8"); want = None
        if len(data) > MAX_TEXT: raise SampleError("A text sample may be at most %d bytes." % MAX_TEXT)
        if ext not in TEXT_EXT: raise SampleError("A text sample ends in one of: %s." % ", ".join(sorted(TEXT_EXT)))
    if want and ext != want: raise SampleError("A %s sample must have a name that ends in %s." % (kind, want))
    base = sample_dir(job_dir, cid); os.makedirs(base, exist_ok=True)
    if not os.path.exists(path) and len(list_files(job_dir, cid)) >= MAX_FILES: raise SampleError("A card may have at most %d sample files." % MAX_FILES)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f: f.write(data)
    replace_file(tmp, path)
    return {"file": rel, "bytes": len(data)}

def list_files(job_dir, cid):
    base = sample_dir(job_dir, cid); out = []
    for d, _, fs in os.walk(base):
        for f in fs:
            if not f.endswith(".tmp"): out.append(os.path.relpath(os.path.join(d, f), base).replace(os.sep, "/"))
    return sorted(out)

# ---------- reading files back as text
_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main", "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
       "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main", "pr": "http://schemas.openxmlformats.org/package/2006/relationships"}

def _colnum(ref):
    m = re.match(r"([A-Z]+)", ref or ""); n = 0
    for ch in (m.group(1) if m else "A"): n = n * 26 + ord(ch) - 64
    return n - 1

MAX_MEMBER = 16 * 1024 * 1024      # bytes one XML member may expand to
MAX_EXPANDED = 48 * 1024 * 1024    # bytes all members of one archive may expand to
MAX_MEMBERS = 300
MAX_STRINGS = 100000
MAX_OUT = 4 * READ_CAP             # characters of output kept while parsing; the reader cuts to READ_CAP afterwards

def open_zip(data):
    """a zip archive checked before anything is expanded: how many members, what each and all of them would expand to"""
    z = zipfile.ZipFile(io.BytesIO(data)); infos = z.infolist()
    if len(infos) > MAX_MEMBERS: raise SampleError("the archive has %d members (the most read is %d)" % (len(infos), MAX_MEMBERS))
    if any(i.file_size > MAX_MEMBER for i in infos) or sum(i.file_size for i in infos) > MAX_EXPANDED: raise SampleError("the archive would expand to more than the limit")
    return z

def member(z, name):
    """one member's bytes, read with a hard limit whatever its header says"""
    with z.open(name) as f: b = f.read(MAX_MEMBER + 1)
    if len(b) > MAX_MEMBER: raise SampleError("a member of the archive is larger than the limit")
    return b

def xlsx_text(data):
    z = open_zip(data); names = set(z.namelist())
    strings = []
    if "xl/sharedStrings.xml" in names:
        for si in ET.fromstring(member(z, "xl/sharedStrings.xml")).findall("m:si", _NS):
            strings.append("".join(t.text or "" for t in si.iter("{%s}t" % _NS["m"]))[:2000])
            if len(strings) >= MAX_STRINGS: break
    wb = ET.fromstring(member(z, "xl/workbook.xml")); rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(member(z, "xl/_rels/workbook.xml.rels")).findall("pr:Relationship", _NS)}
    out = []
    for sh in wb.find("m:sheets", _NS).findall("m:sheet", _NS):
        tgt = rels.get(sh.get("{%s}id" % _NS["r"]), ""); tgt = tgt.lstrip("/"); tgt = tgt if tgt.startswith("xl/") else "xl/" + tgt
        out.append("== sheet %s ==" % sh.get("name"))
        if tgt not in names: out.append("(sheet file missing)"); continue
        for row in ET.fromstring(member(z, tgt)).iter("{%s}row" % _NS["m"]):
            if sum(len(x) for x in out) > MAX_OUT: out.append("(cut: more rows than are read)"); break
            cells = []
            for c in row.findall("m:c", _NS):
                t = c.get("t"); v = c.find("m:v", _NS); isn = c.find("m:is", _NS)
                if t == "s" and v is not None: val = strings[int(v.text)] if int(v.text) < len(strings) else "?"
                elif t == "inlineStr" and isn is not None: val = "".join(x.text or "" for x in isn.iter("{%s}t" % _NS["m"]))
                elif t == "b" and v is not None: val = "TRUE" if v.text == "1" else "FALSE"
                elif v is not None: val = v.text or ""
                else: continue
                if val != "": cells.append("%s=%s" % (c.get("r"), val))
            if cells: out.append("row %s: %s" % (row.get("r"), " | ".join(cells)))
    return "\n".join(out)

def docx_text(data):
    z = open_zip(data); doc = ET.fromstring(member(z, "word/document.xml")); out = []
    for p in doc.iter("{%s}p" % _NS["w"]):
        if sum(len(x) for x in out) > MAX_OUT: out.append("(cut: more text than is read)"); break
        out.append("".join(t.text or "" for t in p.iter("{%s}t" % _NS["w"])))
    return "\n".join(out)

def bytes_text(name, data):
    ext = os.path.splitext(name)[1].lower()
    try:
        if ext == ".xlsx": return xlsx_text(data)
        if ext == ".docx": return docx_text(data)
    except Exception as ex: return "(could not read this %s file: %s)" % (ext[1:], type(ex).__name__)
    return data.decode("utf-8", "replace")

def read_text(path, cap=READ_CAP):
    """the content of a file as text, cut to cap characters (a note says so) -> text"""
    with open(path, "rb") as f: data = f.read(16 * 1024 * 1024)
    t = bytes_text(path, data)
    return t if len(t) <= cap else t[:cap] + "\n... (cut: the file is longer than %d characters)" % cap
