from __future__ import annotations

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import AuthenticatedUser, get_current_user, require_admin, require_merchant
from app.modules.users.schemas import (
    AdminRoleUpdateRequest,
    AdminStatusUpdateRequest,
    AdminUserOut,
    MerchantProfileOut,
    MerchantProfileUpdate,
    UserAddressCreate,
    UserAddressOut,
    UserAddressUpdate,
)
from app.modules.users.service import (
    create_user_address,
    delete_user_address,
    get_merchant_profile,
    list_active_merchants,
    list_admin_users,
    list_user_addresses,
    resolve_account_user_id,
    set_default_user_address,
    update_my_merchant_profile,
    update_user_address,
    update_user_role,
    update_user_status,
)

router = APIRouter(prefix="/api/v1", tags=["users-v1"])


@router.get("/users/me/addresses", response_model=list[UserAddressOut])
async def get_my_addresses(
    user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[UserAddressOut]:
    uid = await resolve_account_user_id(db, user)
    return await list_user_addresses(db, uid)


@router.post("/users/me/addresses", response_model=UserAddressOut, status_code=status.HTTP_201_CREATED)
async def add_my_address(
    req: UserAddressCreate,
    user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserAddressOut:
    uid = await resolve_account_user_id(db, user)
    return await create_user_address(db, user_id=uid, req=req)


@router.put("/users/me/addresses/{address_id}", response_model=UserAddressOut)
async def edit_my_address(
    address_id: int,
    req: UserAddressUpdate,
    user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserAddressOut:
    uid = await resolve_account_user_id(db, user)
    return await update_user_address(db, user_id=uid, address_id=address_id, req=req)


@router.delete("/users/me/addresses/{address_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_my_address(
    address_id: int,
    user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    uid = await resolve_account_user_id(db, user)
    await delete_user_address(db, user_id=uid, address_id=address_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/users/me/addresses/{address_id}/default", response_model=UserAddressOut)
async def mark_default_address(
    address_id: int,
    user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserAddressOut:
    uid = await resolve_account_user_id(db, user)
    return await set_default_user_address(db, user_id=uid, address_id=address_id)


@router.get("/merchants", response_model=list[MerchantProfileOut])
async def get_merchants(
    db: AsyncSession = Depends(get_db),
) -> list[MerchantProfileOut]:
    return await list_active_merchants(db)


@router.get("/merchants/{merchant_id}", response_model=MerchantProfileOut)
async def get_merchant_detail(
    merchant_id: int,
    db: AsyncSession = Depends(get_db),
) -> MerchantProfileOut:
    return await get_merchant_profile(db, merchant_id)


@router.put("/merchants/me/profile", response_model=MerchantProfileOut)
async def edit_my_merchant_profile(
    req: MerchantProfileUpdate,
    user: AuthenticatedUser = Depends(require_merchant),
    db: AsyncSession = Depends(get_db),
) -> MerchantProfileOut:
    assert user.merchant_id is not None
    return await update_my_merchant_profile(db, merchant_id=user.merchant_id, req=req)


@router.get("/admin/users", response_model=list[AdminUserOut])
async def admin_list_users(
    _admin: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> list[AdminUserOut]:
    return await list_admin_users(db)


@router.post("/admin/users/{user_id}/roles", response_model=AdminUserOut)
async def admin_update_user_role(
    user_id: int,
    req: AdminRoleUpdateRequest,
    _admin: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> AdminUserOut:
    return await update_user_role(
        db,
        target_user_id=user_id,
        role_code=req.role_code,
        action=req.action,
    )


@router.patch("/admin/users/{user_id}/status", response_model=AdminUserOut)
async def admin_update_user_status(
    user_id: int,
    req: AdminStatusUpdateRequest,
    _admin: AuthenticatedUser = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> AdminUserOut:
    return await update_user_status(
        db,
        target_user_id=user_id,
        new_status=req.status,
    )
