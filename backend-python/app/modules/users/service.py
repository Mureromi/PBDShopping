from __future__ import annotations

from datetime import UTC, datetime

from fastapi import status
from sqlalchemy import and_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import AppError, ForbiddenError, NotFoundError
from app.core.security import AuthenticatedUser
from app.models.entities import (
    Admin,
    Customer,
    Merchant,
    MerchantProfile,
    User,
    UserAddress,
    UserRole,
)
from app.modules.users.schemas import (
    AdminUserOut,
    MerchantProfileOut,
    MerchantProfileUpdate,
    UserAddressCreate,
    UserAddressOut,
    UserAddressUpdate,
)


def _iso_utc(dt: datetime | None) -> str:
    if dt is None:
        return ""
    return dt.replace(tzinfo=UTC).isoformat()


def _serialize_address(a: UserAddress) -> UserAddressOut:
    return UserAddressOut(
        address_id=int(a.address_id),
        user_id=int(a.user_id),
        recipient_name=a.recipient_name,
        phone=a.phone,
        province=a.province,
        city=a.city,
        district=a.district or "",
        detail_address=a.detail_address,
        postal_code=a.postal_code,
        label=a.label,
        is_default=bool(a.is_default),
        created_at=_iso_utc(a.created_at),
        updated_at=_iso_utc(a.updated_at),
    )


def _serialize_merchant_profile(mp: MerchantProfile) -> MerchantProfileOut:
    return MerchantProfileOut(
        merchant_id=int(mp.merchant_id),
        owner_user_id=int(mp.owner_user_id),
        store_name=mp.store_name,
        store_slug=mp.store_slug,
        status=mp.status,
        contact_phone=mp.contact_phone,
        business_address=mp.business_address,
        description=mp.description or "",
        rating=f"{mp.rating:.2f}",
        created_at=_iso_utc(mp.created_at),
        updated_at=_iso_utc(mp.updated_at),
    )


def _serialize_admin_user(u: User) -> AdminUserOut:
    return AdminUserOut(
        user_id=int(u.user_id),
        username=u.username,
        display_name=u.display_name,
        email=u.email,
        phone=u.phone,
        status=u.status,
        roles=sorted({r.role_code for r in (u.roles or [])}),
        legacy_customer_id=int(u.legacy_customer_id) if u.legacy_customer_id is not None else None,
        legacy_merchant_id=int(u.legacy_merchant_id) if u.legacy_merchant_id is not None else None,
        legacy_admin_id=int(u.legacy_admin_id) if u.legacy_admin_id is not None else None,
        created_at=_iso_utc(u.created_at),
    )


async def resolve_account_user_id(db: AsyncSession, user: AuthenticatedUser) -> int:
    """Resolve the unified users.user_id for an authenticated principal."""
    if user.account_user_id is not None:
        return int(user.account_user_id)
    if user.role == "customer":
        stmt = select(User.user_id).where(User.legacy_customer_id == user.user_id)
    elif user.role == "merchant":
        stmt = select(User.user_id).where(User.legacy_merchant_id == user.user_id)
    else:
        stmt = select(User.user_id).where(User.legacy_admin_id == user.user_id)
    uid = (await db.execute(stmt)).scalar_one_or_none()
    if uid is None:
        raise NotFoundError("未找到统一账号档案")
    return int(uid)


def address_to_snapshot(addr: UserAddress) -> dict[str, object]:
    """Build immutable shipping address snapshot persisted on orders."""
    return {
        "address_id": int(addr.address_id),
        "recipient_name": addr.recipient_name,
        "phone": addr.phone,
        "province": addr.province,
        "city": addr.city,
        "district": addr.district or "",
        "detail_address": addr.detail_address,
        "postal_code": addr.postal_code,
        "label": addr.label,
    }


async def list_user_addresses(db: AsyncSession, user_id: int) -> list[UserAddressOut]:
    rows = (
        (
            await db.execute(
                select(UserAddress)
                .where(UserAddress.user_id == user_id)
                .order_by(UserAddress.is_default.desc(), UserAddress.updated_at.desc(), UserAddress.address_id.desc())
            )
        )
        .scalars()
        .all()
    )
    return [_serialize_address(r) for r in rows]


async def _lock_user_for_address_mutation(db: AsyncSession, user_id: int) -> None:
    if db.get_bind().dialect.name != "sqlite":
        await db.execute(select(User.user_id).where(User.user_id == user_id).with_for_update())


async def create_user_address(
    db: AsyncSession, *, user_id: int, req: UserAddressCreate
) -> UserAddressOut:
    await _lock_user_for_address_mutation(db, user_id)
    existing_rows = list(
        (await db.execute(select(UserAddress).where(UserAddress.user_id == user_id))).scalars().all()
    )
    make_default = bool(req.is_default) or len(existing_rows) == 0
    if make_default:
        await db.execute(
            update(UserAddress)
            .where(and_(UserAddress.user_id == user_id, UserAddress.is_default.is_(True)))
            .values(is_default=False)
        )
        await db.flush()

    addr = UserAddress(
        user_id=user_id,
        recipient_name=req.recipient_name.strip(),
        phone=req.phone.strip(),
        province=req.province.strip(),
        city=req.city.strip(),
        district=req.district.strip(),
        detail_address=req.detail_address.strip(),
        postal_code=req.postal_code.strip() if req.postal_code else None,
        label=req.label.strip() if req.label else None,
        is_default=make_default,
    )
    db.add(addr)
    await db.commit()
    await db.refresh(addr)
    return _serialize_address(addr)


async def update_user_address(
    db: AsyncSession, *, user_id: int, address_id: int, req: UserAddressUpdate
) -> UserAddressOut:
    await _lock_user_for_address_mutation(db, user_id)
    addr = await db.get(UserAddress, address_id)
    if addr is None:
        raise NotFoundError("收货地址不存在")
    if int(addr.user_id) != user_id:
        raise ForbiddenError("无权修改其他账号的收货地址")

    if req.is_default is True and not addr.is_default:
        await db.execute(
            update(UserAddress)
            .where(and_(UserAddress.user_id == user_id, UserAddress.is_default.is_(True)))
            .values(is_default=False)
        )
        await db.flush()
        addr.is_default = True
    elif req.is_default is False and addr.is_default:
        addr.is_default = False
        await db.flush()
        nxt = (
            await db.execute(
                select(UserAddress)
                .where(and_(UserAddress.user_id == user_id, UserAddress.address_id != address_id))
                .order_by(UserAddress.updated_at.desc(), UserAddress.address_id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if nxt is not None:
            nxt.is_default = True

    if req.recipient_name is not None:
        addr.recipient_name = req.recipient_name.strip()
    if req.phone is not None:
        addr.phone = req.phone.strip()
    if req.province is not None:
        addr.province = req.province.strip()
    if req.city is not None:
        addr.city = req.city.strip()
    if req.district is not None:
        addr.district = req.district.strip()
    if req.detail_address is not None:
        addr.detail_address = req.detail_address.strip()
    if req.postal_code is not None:
        addr.postal_code = req.postal_code.strip() or None
    if req.label is not None:
        addr.label = req.label.strip() or None

    await db.commit()
    await db.refresh(addr)
    return _serialize_address(addr)


async def delete_user_address(
    db: AsyncSession, *, user_id: int, address_id: int
) -> None:
    from app.models.entities import Order

    await _lock_user_for_address_mutation(db, user_id)
    addr = await db.get(UserAddress, address_id)
    if addr is None:
        raise NotFoundError("收货地址不存在")
    if int(addr.user_id) != user_id:
        raise ForbiddenError("无权删除其他账号的收货地址")
    was_default = bool(addr.is_default)
    # Preserve immutable shipping_address_snapshot on historical orders while detaching FK cleanly.
    await db.execute(
        update(Order)
        .where(Order.shipping_address_id == address_id)
        .values(shipping_address_id=None)
    )
    await db.delete(addr)
    await db.flush()
    if was_default:
        nxt = (
            await db.execute(
                select(UserAddress)
                .where(UserAddress.user_id == user_id)
                .order_by(UserAddress.updated_at.desc(), UserAddress.address_id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if nxt is not None:
            nxt.is_default = True
    await db.commit()


async def set_default_user_address(
    db: AsyncSession, *, user_id: int, address_id: int
) -> UserAddressOut:
    await _lock_user_for_address_mutation(db, user_id)
    addr = await db.get(UserAddress, address_id)
    if addr is None:
        raise NotFoundError("收货地址不存在")
    if int(addr.user_id) != user_id:
        raise ForbiddenError("无权操作其他账号的收货地址")
    if not addr.is_default:
        await db.execute(
            update(UserAddress)
            .where(and_(UserAddress.user_id == user_id, UserAddress.is_default.is_(True)))
            .values(is_default=False)
        )
        await db.flush()
        addr.is_default = True
    await db.commit()
    await db.refresh(addr)
    return _serialize_address(addr)


async def list_active_merchants(db: AsyncSession) -> list[MerchantProfileOut]:
    rows = (
        (
            await db.execute(
                select(MerchantProfile)
                .where(MerchantProfile.status == "ACTIVE")
                .order_by(MerchantProfile.merchant_id.asc())
            )
        )
        .scalars()
        .all()
    )
    return [_serialize_merchant_profile(r) for r in rows]


async def get_merchant_profile(db: AsyncSession, merchant_id: int) -> MerchantProfileOut:
    mp = await db.get(MerchantProfile, merchant_id)
    if mp is None:
        raise NotFoundError("商家档案不存在")
    return _serialize_merchant_profile(mp)


async def update_my_merchant_profile(
    db: AsyncSession, *, merchant_id: int, req: MerchantProfileUpdate
) -> MerchantProfileOut:
    mp = await db.get(MerchantProfile, merchant_id)
    if mp is None:
        raise NotFoundError("商家档案不存在")
    if mp.status != "ACTIVE":
        raise AppError(
            code="MERCHANT_NOT_ACTIVE",
            message=f"店铺当前状态为 {mp.status}，无法修改店铺资料",
            status_code=status.HTTP_403_FORBIDDEN,
        )
    legacy = await db.get(Merchant, merchant_id)

    if req.store_name is not None:
        mp.store_name = req.store_name.strip()
        if legacy is not None:
            legacy.merchant_name = mp.store_name
    if req.contact_phone is not None:
        mp.contact_phone = req.contact_phone.strip() or None
        if legacy is not None:
            legacy.phone_number = mp.contact_phone
    if req.business_address is not None:
        mp.business_address = req.business_address.strip() or None
        if legacy is not None:
            legacy.merchant_address = mp.business_address
    if req.description is not None:
        mp.description = req.description.strip()

    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise AppError(
            code="STORE_NAME_CONFLICT",
            message="店铺名称已被其他商家使用",
            status_code=status.HTTP_409_CONFLICT,
        ) from exc
    await db.refresh(mp)
    return _serialize_merchant_profile(mp)


async def _pick_unique_value(db: AsyncSession, model_col, desired: str, suffix: str, max_len: int) -> str:
    base = (desired or "").strip() or suffix
    candidate = base[:max_len]
    exists = (await db.execute(select(model_col).where(model_col == candidate))).scalar_one_or_none()
    if exists is None:
        return candidate
    alt = f"{base[: max(1, max_len - len(suffix) - 1)]}-{suffix}"[:max_len]
    idx = 1
    while (await db.execute(select(model_col).where(model_col == alt))).scalar_one_or_none() is not None:
        tail = f"-{suffix}-{idx}"
        alt = f"{base[: max(1, max_len - len(tail))]}{tail}"[:max_len]
        idx += 1
    return alt


async def list_admin_users(db: AsyncSession) -> list[AdminUserOut]:
    rows = (
        (
            await db.execute(
                select(User)
                .options(selectinload(User.roles))
                .order_by(User.user_id.asc())
            )
        )
        .scalars()
        .all()
    )
    return [_serialize_admin_user(u) for u in rows]


async def update_user_role(
    db: AsyncSession, *, target_user_id: int, role_code: str, action: str
) -> AdminUserOut:
    u = (
        await db.execute(
            select(User)
            .where(User.user_id == target_user_id)
            .options(selectinload(User.roles))
        )
    ).scalar_one_or_none()
    if u is None:
        raise NotFoundError("用户不存在")

    existing_role = (
        await db.execute(
            select(UserRole).where(
                UserRole.user_id == target_user_id, UserRole.role_code == role_code
            )
        )
    ).scalar_one_or_none()

    if action == "grant":
        if role_code == "customer" and u.legacy_customer_id is None:
            cname = await _pick_unique_value(
                db, Customer.customer_name, u.username, f"u{u.user_id}", 255
            )
            cust = Customer(
                customer_name=cname,
                password=u.password_hash,
                money=0,
                phone_number=u.phone,
            )
            db.add(cust)
            await db.flush()
            u.legacy_customer_id = int(cust.customer_id)
        elif role_code == "merchant" and u.legacy_merchant_id is None:
            mname = await _pick_unique_value(
                db, Merchant.merchant_name, u.username, f"u{u.user_id}", 255
            )
            merch = Merchant(
                merchant_name=mname,
                password=u.password_hash,
                phone_number=u.phone,
            )
            db.add(merch)
            await db.flush()
            u.legacy_merchant_id = int(merch.merchant_id)
            store_name = await _pick_unique_value(
                db, MerchantProfile.store_name, u.display_name, f"m{int(merch.merchant_id)}", 160
            )
            db.add(
                MerchantProfile(
                    merchant_id=int(merch.merchant_id),
                    owner_user_id=int(u.user_id),
                    store_name=store_name,
                    store_slug=f"merchant-{int(merch.merchant_id)}",
                    status="ACTIVE",
                    contact_phone=u.phone,
                    description="",
                )
            )
        elif role_code == "admin" and u.legacy_admin_id is None:
            aname = await _pick_unique_value(
                db, Admin.admin_name, u.username, f"u{u.user_id}", 50
            )
            adm = Admin(admin_name=aname, password=u.password_hash)
            db.add(adm)
            await db.flush()
            u.legacy_admin_id = int(adm.admin_id)
        if existing_role is None:
            db.add(UserRole(user_id=target_user_id, role_code=role_code))
    else:
        if existing_role is not None:
            if len(u.roles) <= 1:
                raise AppError(
                    code="CANNOT_REVOKE_LAST_ROLE",
                    message="至少保留一个用户角色",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )
            await db.delete(existing_role)

    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise AppError(
            code="ROLE_PROVISION_CONFLICT",
            message="角色开通或店铺名称存在并发冲突，请重试",
            status_code=status.HTTP_409_CONFLICT,
        ) from exc

    refreshed = (
        await db.execute(
            select(User)
            .where(User.user_id == target_user_id)
            .options(selectinload(User.roles))
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    return _serialize_admin_user(refreshed)


async def update_user_status(
    db: AsyncSession, *, target_user_id: int, new_status: str
) -> AdminUserOut:
    u = (
        await db.execute(
            select(User)
            .where(User.user_id == target_user_id)
            .options(selectinload(User.roles))
        )
    ).scalar_one_or_none()
    if u is None:
        raise NotFoundError("用户不存在")
    u.status = new_status
    await db.commit()
    await db.refresh(u)
    return _serialize_admin_user(u)
