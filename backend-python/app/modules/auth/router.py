from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import UnauthorizedError
from app.core.logging import trace_id_var
from app.core.money import cents_to_yuan_str
from app.core.ratelimit import rate_limit_dep
from app.core.security import (
    AuthenticatedUser,
    create_access_token,
    get_current_user,
    revoke_token_jti,
    verify_password,
)
from app.models.entities import Admin, Customer, Merchant
from app.modules.auth.schemas import AuthUserInfo, LoginRequest, LoginResponse

router = APIRouter(prefix="/api/v1/auth", tags=["auth-v1"])


async def _find_account(
    db: AsyncSession,
    username: str,
    password: str,
    role: str | None,
) -> AuthUserInfo | None:
    roles_to_check = [role] if role else ["customer", "merchant", "admin"]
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
                )
    return None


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
    if user.role == "customer":
        row = await db.get(Customer, user.user_id)
        if row is None:
            raise UnauthorizedError("账号不存在")
        return AuthUserInfo(
            user_id=row.customer_id,
            username=row.customer_name,
            role="customer",
            display_name=row.customer_name,
            balance=cents_to_yuan_str(row.money),
        )
    if user.role == "merchant":
        row = await db.get(Merchant, user.user_id)
        if row is None:
            raise UnauthorizedError("账号不存在")
        return AuthUserInfo(
            user_id=row.merchant_id,
            username=row.merchant_name,
            role="merchant",
            display_name=row.merchant_name,
        )
    row = await db.get(Admin, user.user_id)
    if row is None:
        raise UnauthorizedError("账号不存在")
    return AuthUserInfo(
        user_id=row.admin_id,
        username=row.admin_name,
        role="admin",
        display_name=row.admin_name,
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
