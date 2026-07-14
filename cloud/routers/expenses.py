"""Expenses API — business costs that feed the P&L and GST estimate."""
import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth import require_api_key
from ..db import get_db
from ..models import Expense
from ..schemas import ExpenseIn, ExpenseOut, ExpenseUpdate

router = APIRouter(prefix="/expenses", tags=["expenses"], dependencies=[Depends(require_api_key)])


@router.get("", response_model=list[ExpenseOut])
def list_expenses(
    db: Session = Depends(get_db),
    category: Optional[str] = None,
    limit: int = Query(500, le=2000),
):
    stmt = select(Expense)
    if category:
        stmt = stmt.where(Expense.category == category)
    stmt = stmt.order_by(Expense.expense_date.desc().nullslast(), Expense.id.desc()).limit(limit)
    return db.execute(stmt).scalars().all()


@router.post("", response_model=ExpenseOut, status_code=201)
def create_expense(payload: ExpenseIn, db: Session = Depends(get_db)):
    data = payload.model_dump()
    data["expense_date"] = data["expense_date"] or datetime.datetime.now(
        datetime.timezone.utc).date().isoformat()
    exp = Expense(**data)
    db.add(exp)
    db.commit()
    db.refresh(exp)
    return exp


@router.patch("/{expense_id}", response_model=ExpenseOut)
def update_expense(expense_id: int, payload: ExpenseUpdate, db: Session = Depends(get_db)):
    exp = db.get(Expense, expense_id)
    if not exp:
        raise HTTPException(404, "Expense not found")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(exp, k, v)
    db.commit()
    db.refresh(exp)
    return exp


@router.delete("/{expense_id}")
def delete_expense(expense_id: int, db: Session = Depends(get_db)):
    exp = db.get(Expense, expense_id)
    if not exp:
        raise HTTPException(404, "Expense not found")
    db.delete(exp)
    db.commit()
    return {"deleted": True, "id": expense_id}
