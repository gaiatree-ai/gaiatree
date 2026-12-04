# Tools for this job


def read_stock_note(slots):
    """Read the stock note and say what it states (source: stock_notes.txt).

    Statuses: sold_out, in_stock, not_said.
    Gives "Fact": one plain sentence the write card turns into a friendly line.
    """
    note = (slots.get("Stock note") or "").lower()
    if "sold out" in note or "out of stock" in note:
        return "sold_out", {"Fact": "The plant is sold out. Say sorry."}
    if "in stock" in note:
        return "in_stock", {"Fact": "The plant is in stock. The owner will confirm."}
    return "not_said", {"Fact": "Stock is counted on Mondays. The owner will check."}
