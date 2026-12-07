"""A period's sales as a file for Xero's invoice import.

docs/superpowers/specs/2026-11-27-xero-sales-export.md; the rows are built in
`core/xero_export.py`. Money, so staff and above, as every money read is:
overseas staff are refused.
"""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core import xero_export
from app.core.dependencies import require_staff
from app.database import get_db
from app.models.user import User

router = APIRouter(prefix="/accounting/xero", tags=["accounting"])


@router.get("/sales.csv")
def sales_csv(
    date_from: date = Query(..., description="First invoice or credit date, ISO"),
    date_to: date = Query(..., description="Last invoice or credit date, ISO"),
    # Xero's account codes are up to ten letters and digits; 200 is its Sales.
    account_code: str = Query("200", pattern=r"^[A-Za-z0-9][A-Za-z0-9.\-]{0,9}$"),
    db: Session = Depends(get_db),
    _user: User = Depends(require_staff),
):
    """Every invoice and credit note dated in the range, as Xero's CSV."""
    if date_to < date_from:
        raise HTTPException(status_code=400, detail="The range ends before it starts.")
    try:
        rows = xero_export.sales(db, date_from, date_to, account_code)
    except (
        xero_export.TooManyRows,
        xero_export.UnsafeContact,
        xero_export.SharedContactNames,
    ) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    name = f"xero-sales-{date_from.isoformat()}-to-{date_to.isoformat()}.csv"
    return Response(
        content=xero_export.to_csv(rows),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "X-Row-Count": str(len(rows)),
        },
    )
