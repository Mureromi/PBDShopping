from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import AuthenticatedUser, require_customer
from app.modules.cart.schemas import (
    CartConfirmPreviewOut,
    CartConfirmRequest,
    CartConfirmResultOut,
    CartPreviewCreateRequest,
    CartQtyUpdateRequest,
    CartSummaryOut,
)
from app.modules.cart.service import (
    cancel_cart_confirmation,
    confirm_cart_addition,
    create_cart_confirmation_preview,
    get_enriched_cart,
    list_pending_confirmations,
    remove_cart_item,
    update_cart_item_quantity,
)

router = APIRouter(prefix="/api/v1/cart", tags=["cart-v1"])


@router.get("/items", response_model=CartSummaryOut)
async def get_my_cart(
    user: AuthenticatedUser = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
) -> CartSummaryOut:
    return await get_enriched_cart(db, user.user_id)


@router.put("/items/{cart_item_id}", response_model=CartSummaryOut)
async def update_my_cart_item(
    cart_item_id: int,
    req: CartQtyUpdateRequest,
    user: AuthenticatedUser = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
) -> CartSummaryOut:
    return await update_cart_item_quantity(
        db, customer_id=user.user_id, cart_item_id=cart_item_id, quantity=req.quantity
    )


@router.delete("/items/{cart_item_id}", response_model=CartSummaryOut)
async def delete_my_cart_item(
    cart_item_id: int,
    user: AuthenticatedUser = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
) -> CartSummaryOut:
    return await remove_cart_item(db, customer_id=user.user_id, cart_item_id=cart_item_id)


@router.get("/confirmations", response_model=list[CartConfirmPreviewOut])
async def get_my_pending_confirmations(
    session_id: str | None = Query(default=None),
    user: AuthenticatedUser = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
) -> list[CartConfirmPreviewOut]:
    return await list_pending_confirmations(db, customer_id=user.user_id, session_id=session_id)


@router.post("/confirmations/preview", response_model=CartConfirmPreviewOut)
async def create_preview(
    req: CartPreviewCreateRequest,
    user: AuthenticatedUser = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
) -> CartConfirmPreviewOut:
    return await create_cart_confirmation_preview(
        db,
        customer_id=user.user_id,
        product_id=req.product_id,
        sku_id=req.sku_id,
        quantity=req.quantity,
        session_id=req.session_id,
        selected_options=req.selected_options,
    )


@router.post("/confirm", response_model=CartConfirmResultOut)
async def confirm_preview(
    req: CartConfirmRequest,
    user: AuthenticatedUser = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
) -> CartConfirmResultOut:
    return await confirm_cart_addition(
        db,
        customer_id=user.user_id,
        token=req.confirmation_token,
        session_id=req.session_id,
    )


@router.post("/confirmations/{token}/cancel", response_model=CartConfirmPreviewOut)
async def cancel_preview(
    token: str,
    session_id: str | None = Query(default=None),
    user: AuthenticatedUser = Depends(require_customer),
    db: AsyncSession = Depends(get_db),
) -> CartConfirmPreviewOut:
    return await cancel_cart_confirmation(
        db, customer_id=user.user_id, token=token, session_id=session_id
    )
