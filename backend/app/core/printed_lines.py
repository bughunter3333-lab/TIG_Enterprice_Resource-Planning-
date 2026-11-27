"""What a customer's priced document shows of a job's lines.

The invoice, quote and proforma print these (`routers/pdf.py`), and the Xero
export sends them (`core/xero_export.py`), so what Xero holds of an invoice is
what the customer was given.
"""


def printable_lines(job) -> list:
    """The lines a customer's priced document shows.

    Not hidden lines — 'Hide' is how a line is kept off what the customer sees
    — and not section or note markers. The invoice printed hidden lines (F34);
    their amounts are still in the totals, as they always were.
    """
    return [
        it
        for it in (job.items or [])
        if it.display_type not in ("section", "note") and not it.hide
    ]


def described(item) -> str:
    """A line as the document names it: its code and description."""
    if item.stock_code and item.description:
        return f"{item.stock_code} — {item.description}"
    return item.description or item.stock_code or ""
