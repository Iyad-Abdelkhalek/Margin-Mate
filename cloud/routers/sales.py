"""Sales API — the ledger of what actually sold (and for how much)."""
import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import require_api_key
from ..db import get_db
from ..models import InventoryItem, Sale
from ..schemas import SaleIn, SaleOut

router = APIRouter(prefix="/sales", tags=["sales"], dependencies=[Depends(require_api_key)])


@router.get("", response_model=list[SaleOut])
def list_sales(
    db: Session = Depends(get_db),
    platform: Optional[str] = None,
    limit: int = Query(500, le=2000),
):
    stmt = select(Sale)
    if platform:
        stmt = stmt.where(Sale.platform == platform)
    stmt = stmt.order_by(Sale.sale_date.desc().nullslast(), Sale.id.desc()).limit(limit)
    return db.execute(stmt).scalars().all()


@router.post("", response_model=SaleOut, status_code=201)
def create_sale(payload: SaleIn, db: Session = Depends(get_db)):
    """Manual sale with its own cost basis — not linked to an inventory item.
    (To sell from stock, use POST /inventory/{id}/sell.)"""
    qty = payload.quantity_sold
    if qty < 1:
        raise HTTPException(422, "quantity_sold must be at least 1")
    sale = Sale(
        product_name=payload.product_name,
        quantity_sold=qty,
        sale_price=round(payload.sale_price / qty, 4),
        cost_price=float(payload.cost_price or 0),
        shipping_cost=float(payload.shipping_cost or 0),
        sale_date=payload.sale_date or datetime.datetime.now(datetime.timezone.utc).date().isoformat(),
        order_ref=payload.order_ref,
        platform=payload.platform,
        status="completed",
        notes=payload.notes,
    )
    db.add(sale)
    db.commit()
    db.refresh(sale)
    return sale


@router.delete("/{sale_id}")
def delete_sale(sale_id: int, restock: bool = Query(True), db: Session = Depends(get_db)):
    """Delete a sale; by default the units go back into the linked inventory item."""
    sale = db.get(Sale, sale_id)
    if not sale:
        raise HTTPException(404, "Sale not found")
    if restock and sale.inventory_id:
        item = db.get(InventoryItem, sale.inventory_id)
        if item:
            item.quantity = (item.quantity or 0) + (sale.quantity_sold or 0)
    db.delete(sale)
    db.commit()
    return {"deleted": True, "id": sale_id}
