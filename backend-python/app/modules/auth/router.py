from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import AppError, UnauthorizedError
from app.core.logging import trace_id_var
from app.core.money import cents_to_yuan_str
from app.core.ratelimit import rate_limit_dep
from app.core.security import (
    AuthenticatedUser,
    create_access_token,
    get_current_user,
    hash_password,
    revoke_token_jti,
    verify_password,
)
from app.models.entities import Admin, Customer, Merchant, User, UserRole
from app.modules.auth.schemas import AuthUserInfo, LoginRequest, LoginResponse, RegisterRequest

router = APIRouter(prefix="/api/v1/auth", tags=["auth-v1"])

_ROLE_ORDER = ("customer", "merchant", "admin")


async def _find_account(
    db: AsyncSession,
    username: str,
    password: str,
    role: str | None,
) -> AuthUserInfo | None:
    # 1. Authenticate against unified users + user_roles FIRST
    unified_user = (
        await db.execute(
            select(User)
            .where(User.username == username)
            .options(selectinload(User.roles))
        )
    ).scalar_one_or_none()

    if unified_user is not None:
        if not verify_password(password, unified_user.password_hash):
            return None
        if unified_user.status != "ACTIVE":
            raise AppError(
                code="ACCOUNT_DISABLED",
                message=f"账号当前状态为 {unified_user.status}，无法登录",
                status_code=status.HTTP_403_FORBIDDEN,
            )
        user_roles = sorted({r.role_code for r in (unified_user.roles or [])})
        if role:
            if role not in user_roles:
                return None
            chosen_role = role
        else:
            chosen_role = next((r for r in _ROLE_ORDER if r in user_roles), None)
            if chosen_role is None:
                return None

        balance_str: str | None = None
        if chosen_role == "customer" and unified_user.legacy_customer_id is not None:
            cust = await db.get(Customer, unified_user.legacy_customer_id)
            if cust is None:
                return None
            legacy_id = int(cust.customer_id)
            balance_str = cents_to_yuan_str(cust.money)
        elif chosen_role == "merchant" and unified_user.legacy_merchant_id is not None:
            merch = await db.get(Merchant, unified_user.legacy_merchant_id)
            if merch is None:
                return None
            legacy_id = int(merch.merchant_id)
        elif chosen_role == "admin" and unified_user.legacy_admin_id is not None:
            adm = await db.get(Admin, unified_user.legacy_admin_id)
            if adm is None:
                return None
            legacy_id = int(adm.admin_id)
        else:
            return None

        return AuthUserInfo(
            user_id=legacy_id,
            username=unified_user.username,
            role=chosen_role,  # type: ignore[arg-type]
            display_name=unified_user.display_name,
            balance=balance_str,
            account_user_id=int(unified_user.user_id),
            roles=user_roles,
            status=unified_user.status,
            email=unified_user.email,
            phone=unified_user.phone,
        )

    # 2. Fallback to legacy customer / merchant / admin tables for accounts inserted directly
    roles_to_check = [role] if role else list(_ROLE_ORDER)
    for r in roles_to_check:
        if r == "customer":
            row = (
                await db.execute(select(Customer).where(Customer.customer_name == username))
            ).scalar_one_or_none()
            if row and verify_password(password, row.password):
                return AuthUserInfo(
                    user_id=row.customer_id,
                    username=row.customer_name,
                    role="customer",
                    display_name=row.customer_name,
                    balance=cents_to_yuan_str(row.money),
                    roles=["customer"],
                )
        elif r == "merchant":
            row = (
                await db.execute(select(Merchant).where(Merchant.merchant_name == username))
            ).scalar_one_or_none()
            if row and verify_password(password, row.password):
                return AuthUserInfo(
                    user_id=row.merchant_id,
                    username=row.merchant_name,
                    role="merchant",
                    display_name=row.merchant_name,
                    roles=["merchant"],
                )
        elif r == "admin":
            row = (
                await db.execute(select(Admin).where(Admin.admin_name == username))
            ).scalar_one_or_none()
            if row and verify_password(password, row.password):
                return AuthUserInfo(
                    user_id=row.admin_id,
                    username=row.admin_name,
                    role="admin",
                    display_name=row.admin_name,
                    roles=["admin"],
                )
    return None


@router.post(
    "/register",
    response_model=LoginResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(rate_limit_dep("login", "rate_limit_login"))],
)
async def register(
    req: RegisterRequest,
    db: AsyncSession = Depends(get_db),
) -> LoginResponse:
    uname = req.username.strip()
    if len(uname) < 2:
        raise AppError(
            code="INVALID_USERNAME",
            message="用户名长度至少为 2 个字符",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    email = req.email.strip() if req.email and req.email.strip() else None
    phone = req.phone.strip() if req.phone and req.phone.strip() else None
    display_name = req.display_name.strip() if req.display_name and req.display_name.strip() else uname

    existing_u = (await db.execute(select(User.user_id).where(User.username == uname))).scalar_one_or_none()
    existing_c = (
        await db.execute(select(Customer.customer_id).where(Customer.customer_name == uname))
    ).scalar_one_or_none()
    existing_m = (
        await db.execute(select(Merchant.merchant_id).where(Merchant.merchant_name == uname))
    ).scalar_one_or_none()
    existing_a = (
        await db.execute(select(Admin.admin_id).where(Admin.admin_name == uname))
    ).scalar_one_or_none()
    if any(x is not None for x in (existing_u, existing_c, existing_m, existing_a)):
        raise AppError(
            code="USERNAME_TAKEN",
            message="该用户名已被注册",
            status_code=status.HTTP_409_CONFLICT,
        )
    if email is not None:
        existing_email = (await db.execute(select(User.user_id).where(User.email == email))).scalar_one_or_none()
        if existing_email is not None:
            raise AppError(
                code="EMAIL_TAKEN",
                message="该邮箱已被绑定",
                status_code=status.HTTP_409_CONFLICT,
            )

    pw_hash = hash_password(req.password)
    try:
        cust = Customer(
            customer_name=uname,
            password=pw_hash,
            money=0,
            phone_number=phone,
        )
        db.add(cust)
        await db.flush()

        unified_user = User(
            username=uname,
            password_hash=pw_hash,
            display_name=display_name,
            email=email,
            phone=phone,
            status="ACTIVE",
            legacy_customer_id=int(cust.customer_id),
        )
        db.add(unified_user)
        await db.flush()

        db.add(UserRole(user_id=int(unified_user.user_id), role_code="customer"))
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise AppError(
            code="USERNAME_TAKEN",
            message="用户名或邮箱已被使用",
            status_code=status.HTTP_409_CONFLICT,
        ) from exc

    settings = get_settings()
    user_info = AuthUserInfo(
        user_id=int(cust.customer_id),
        username=uname,
        role="customer",
        display_name=display_name,
        balance=cents_to_yuan_str(cust.money),
        account_user_id=int(unified_user.user_id),
        roles=["customer"],
        status="ACTIVE",
        email=email,
        phone=phone,
    )
    token = create_access_token(
        username=user_info.username,
        user_type="customer",
        user_id=user_info.user_id,
        account_user_id=user_info.account_user_id,
        roles=user_info.roles,
    )
    return LoginResponse(
        access_token=token,
        expires_in=settings.jwt_expire_minutes * 60,
        user=user_info,
        trace_id=trace_id_var.get(),
    )


@router.post(
    "/login",
    response_model=LoginResponse,
    dependencies=[Depends(rate_limit_dep("login", "rate_limit_login"))],
)
async def login(
    req: LoginRequest,
    db: AsyncSession = Depends(get_db),
) -> LoginResponse:
    user_info = await _find_account(db, req.username.strip(), req.password, req.role)
    if user_info is None:
        raise UnauthorizedError("用户名或密码错误")

    settings = get_settings()
    token = create_access_token(
        username=user_info.username,
        user_type=user_info.role,
        user_id=user_info.user_id,
        account_user_id=user_info.account_user_id,
        roles=user_info.roles,
    )
    return LoginResponse(
        access_token=token,
        expires_in=settings.jwt_expire_minutes * 60,
        user=user_info,
        trace_id=trace_id_var.get(),
    )


@router.post("/logout", status_code=status.HTTP_200_OK)
async def logout(user: AuthenticatedUser = Depends(get_current_user)) -> dict[str, str]:
    revoke_token_jti(user.raw_claims.get("jti"), user.raw_claims.get("exp"))
    return {"status": "logged_out", "trace_id": trace_id_var.get()}


@router.get("/me", response_model=AuthUserInfo)
async def get_me(
    user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AuthUserInfo:
    u_row: User | None = None
    if user.account_user_id is not None:
        u_row = (
            await db.execute(
                select(User)
                .where(User.user_id == user.account_user_id)
                .options(selectinload(User.roles))
            )
        ).scalar_one_or_none()
    if u_row is None:
        if user.role == "customer":
            u_row = (
                await db.execute(
                    select(User)
                    .where(User.legacy_customer_id == user.user_id)
                    .options(selectinload(User.roles))
                )
            ).scalar_one_or_none()
        elif user.role == "merchant":
            u_row = (
                await db.execute(
                    select(User)
                    .where(User.legacy_merchant_id == user.user_id)
                    .options(selectinload(User.roles))
                )
            ).scalar_one_or_none()
        else:
            u_row = (
                await db.execute(
                    select(User)
                    .where(User.legacy_admin_id == user.user_id)
                    .options(selectinload(User.roles))
                )
            ).scalar_one_or_none()

    roles_list = sorted({r.role_code for r in u_row.roles}) if u_row else list(user.roles or [user.role])
    acc_uid = int(u_row.user_id) if u_row else None
    acc_status = u_row.status if u_row else "ACTIVE"
    acc_email = u_row.email if u_row else None
    acc_phone = u_row.phone if u_row else None

    if user.role == "customer":
        row = await db.get(Customer, user.user_id)
        if row is None:
            raise UnauthorizedError("账号不存在")
        return AuthUserInfo(
            user_id=row.customer_id,
            username=row.customer_name,
            role="customer",
            display_name=u_row.display_name if u_row else row.customer_name,
            balance=cents_to_yuan_str(row.money),
            account_user_id=acc_uid,
            roles=roles_list,
            status=acc_status,
            email=acc_email,
            phone=acc_phone,
        )
    if user.role == "merchant":
        row = await db.get(Merchant, user.user_id)
        if row is None:
            raise UnauthorizedError("账号不存在")
        return AuthUserInfo(
            user_id=row.merchant_id,
            username=row.merchant_name,
            role="merchant",
            display_name=u_row.display_name if u_row else row.merchant_name,
            account_user_id=acc_uid,
            roles=roles_list,
            status=acc_status,
            email=acc_email,
            phone=acc_phone,
        )
    row = await db.get(Admin, user.user_id)
    if row is None:
        raise UnauthorizedError("账号不存在")
    return AuthUserInfo(
        user_id=row.admin_id,
        username=row.admin_name,
        role="admin",
        display_name=u_row.display_name if u_row else row.admin_name,
        account_user_id=acc_uid,
        roles=roles_list,
        status=acc_status,
        email=acc_email,
        phone=acc_phone,
    )


@router.get("/demo-accounts")
async def list_demo_accounts() -> dict[str, object]:
    """Return non-secret local demo account usernames/roles for dev login hint UI only."""
    settings = get_settings()
    if settings.app_env != "dev":
        return {"enabled": False, "accounts": []}
    return {
        "enabled": True,
        "accounts": [
            {"username": "demo_buyer", "role": "customer", "label": "演示买家 A（demo_buyer）"},
            {"username": "demo_buyer_2", "role": "customer", "label": "演示买家 B（demo_buyer_2）"},
            {"username": "拼宝东自营茶居馆", "role": "merchant", "label": "演示商家（拼宝东自营茶居馆）"},
            {"username": "demo_admin", "role": "admin", "label": "演示管理员（demo_admin）"},
        ],
    }
