"""Sales API — the ledger of what actually sold (and for how much)."""
import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import require_api_key
from ..db import get_db
from ..models import InventoryItem, Preorder, Sale
from ..schemas import SaleIn, SaleOut
from ..stock import consume_fifo
from .preorders import arrive as arrive_preorder_core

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
    (To sell from stock, use POST /inventory/{id}/sell.) A presale may name a
    preorder_id; fulfilling it later auto-arrives that preorder."""
    qty = payload.quantity_sold
    if qty < 1:
        raise HTTPException(422, "quantity_sold must be at least 1")

    cost_each = float(payload.cost_price or 0)
    if payload.preorder_id:
        pre = db.get(Preorder, payload.preorder_id)
        if not pre:
            raise HTTPException(404, "Linked preorder not found")
        if not cost_each:
            cost_each = float(pre.unit_cost or 0)

    sale = Sale(
        product_name=payload.product_name,
        preorder_id=payload.preorder_id,
        quantity_sold=qty,
        sale_price=round(payload.sale_price / qty, 4),
        cost_price=cost_each,
        shipping_cost=float(payload.shipping_cost or 0),
        sale_date=payload.sale_date or datetime.datetime.now(datetime.timezone.utc).date().isoformat(),
        order_ref=payload.order_ref,
        platform=payload.platform,
        status="presale" if payload.presale else "completed",
        notes=payload.notes,
    )
    db.add(sale)
    db.commit()
    db.refresh(sale)
    return sale


@router.post("/{sale_id}/fulfill", response_model=SaleOut)
def fulfill_presale(sale_id: int, db: Session = Depends(get_db),
                    shipping_cost: float = Query(None, ge=0)):
    """Complete a presale: auto-arrive its linked preorder if needed, consume
    FIFO stock, decrement inventory. The sale keeps its original cost basis
    (the app's semantics)."""
    sale = db.get(Sale, sale_id)
    if not sale or sale.status != "presale":
        raise HTTPException(404, "Pre-sale not found")

    inventory_id = sale.inventory_id
    if sale.preorder_id and not inventory_id:
        pre = db.get(Preorder, sale.preorder_id)
        if pre:
            if pre.status != "arrived":
                arrive_preorder_core(db, pre)
            item = db.execute(select(InventoryItem).where(
                InventoryItem.product_name == pre.product_name)).scalars().first()
            if item:
                inventory_id = item.id
                sale.inventory_id = item.id

    if inventory_id:
        item = db.get(InventoryItem, inventory_id)
        if not item:
            raise HTTPException(409, "Linked inventory item not found")
        if (item.quantity or 0) < (sale.quantity_sold or 0):
            raise HTTPException(409, f"Only {item.quantity or 0} in stock")
        consume_fifo(db, inventory_id, sale.quantity_sold or 0)
        item.quantity = (item.quantity or 0) - (sale.quantity_sold or 0)

    sale.status = "completed"
    if shipping_cost is not None:
        sale.shipping_cost = float(shipping_cost)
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
