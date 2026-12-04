# Tools for this job (made-up job for testing tool tests)
import os, zipfile
import xml.etree.ElementTree as ET

_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _work(slots):
    name = (slots.get("Work folder") or "work").strip() or "work"
    p = name if os.path.isabs(name) else os.path.join(os.path.dirname(os.path.abspath(__file__)), name)
    os.makedirs(p, exist_ok=True)
    return p


def _rows(path):
    z = zipfile.ZipFile(path)
    strings = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(_NS + "si"):
            strings.append("".join(t.text or "" for t in si.iter(_NS + "t")))
    rows = []
    for row in ET.fromstring(z.read("xl/worksheets/sheet1.xml")).iter(_NS + "row"):
        cells = []
        for c in row.findall(_NS + "c"):
            v = c.find(_NS + "v")
            if v is None:
                cells.append("")
            elif c.get("t") == "s":
                cells.append(strings[int(v.text)])
            else:
                cells.append(v.text or "")
        rows.append(cells)
    return rows


def read_order_sheet(slots):
    """Read the order sheet and count the orders (every row under the header row).

    Statuses: ok (orders found, a summary file is written in the work folder), empty (the sheet has a header row and no orders), no_file (the sheet is not there).
    Gives "Summary": one plain sentence, "Count": the number of orders.
    """
    path = (slots.get("Order sheet") or "").strip()
    if not path or not os.path.isfile(path):
        return "no_file", {"_note": "the order sheet was not found"}
    rows = _rows(path)
    n = len(rows)
    if n <= 1:
        return "empty", {"Summary": "The order sheet has no orders.", "Count": "0"}
    total = 0
    for r in rows[1:]:
        try:
            total += int(float(r[1]))
        except (IndexError, ValueError):
            pass
    summary = "%d orders, %d plants in total" % (n - 1, total)
    with open(os.path.join(_work(slots), "summary.txt"), "w", encoding="utf-8") as f:
        f.write(summary + "\n")
    return "ok", {"Summary": summary, "Count": str(n - 1)}


def write_label(slots):
    """Write a shipping label file for one customer name in the work folder.

    Statuses: ok (label.txt written), no_name (the name is empty).
    Gives "Label": the label text.
    """
    name = " ".join((slots.get("Customer name") or "").split())
    if not name:
        return "no_name", {"_note": "no customer name"}
    text = "Ship to: " + name.upper()
    with open(os.path.join(_work(slots), "label.txt"), "w", encoding="utf-8") as f:
        f.write(text + "\n")
    return "ok", {"Label": text}
