from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

from app.core.config import get_settings
from app.core.exceptions import ForbiddenError, UnauthorizedError

password_hasher = PasswordHash((Argon2Hasher(),))
bearer_scheme = HTTPBearer(auto_error=False)

# In-process revocation registry mapping jti -> exp unix timestamp (cleared automatically on expiry).
_REVOKED_JTIS: dict[str, int] = {}


def _prune_revoked_tokens(now_ts: int) -> None:
    expired = [jti for jti, exp in _REVOKED_JTIS.items() if exp <= now_ts]
    for jti in expired:
        _REVOKED_JTIS.pop(jti, None)


def revoke_token_jti(jti: str | None, exp_ts: int | None) -> None:
    if not jti:
        return
    now_ts = int(datetime.now(UTC).timestamp())
    _prune_revoked_tokens(now_ts)
    _REVOKED_JTIS[jti] = int(exp_ts or (now_ts + 7200))


def is_jti_revoked(jti: str | None) -> bool:
    if not jti:
        return False
    now_ts = int(datetime.now(UTC).timestamp())
    _prune_revoked_tokens(now_ts)
    return jti in _REVOKED_JTIS


def clear_revoked_tokens() -> None:
    _REVOKED_JTIS.clear()


def hash_password(plain_password: str) -> str:
    return password_hasher.hash(plain_password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    if not hashed_password or not plain_password:
        return False
    try:
        return password_hasher.verify(plain_password, hashed_password)
    except Exception:
        return False


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AuthenticatedUser:
    user_id: int
    username: str
    role: str  # customer | merchant | admin
    raw_claims: dict[str, Any]

    @property
    def customer_id(self) -> int | None:
        return self.user_id if self.role == "customer" else None

    @property
    def merchant_id(self) -> int | None:
        return self.user_id if self.role == "merchant" else None

    @property
    def admin_id(self) -> int | None:
        return self.user_id if self.role == "admin" else None


def create_access_token(
    *,
    username: str,
    user_type: str,
    user_id: int,
    expires_minutes: int | None = None,
) -> str:
    settings = get_settings()
    now = datetime.now(UTC)
    expire = now + timedelta(minutes=expires_minutes or settings.jwt_expire_minutes)
    role = user_type.lower()

    payload: dict[str, Any] = {
        "jti": secrets.token_hex(16),
        "sub": username,
        "userType": role,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": int(now.timestamp()),
        "nbf": int(now.timestamp()),
        "exp": int(expire.timestamp()),
    }
    if role == "customer":
        payload["customerId"] = user_id
    elif role == "merchant":
        payload["merchantId"] = user_id
    elif role == "admin":
        payload["adminId"] = user_id

    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> AuthenticatedUser:
    settings = get_settings()
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer,
            audience=settings.jwt_audience,
            options={"require": ["exp", "iss", "aud", "sub", "userType"]},
        )
    except jwt.PyJWTError as exc:
        raise UnauthorizedError("令牌无效或已过期") from exc

    if is_jti_revoked(claims.get("jti")):
        raise UnauthorizedError("登录已退出，请重新登录")

    role = str(claims.get("userType", "")).lower()
    username = str(claims.get("sub", ""))
    if role == "customer":
        uid = claims.get("customerId")
    elif role == "merchant":
        uid = claims.get("merchantId")
    elif role == "admin":
        uid = claims.get("adminId")
    else:
        raise UnauthorizedError("未知用户角色")

    if uid is None:
        raise UnauthorizedError("令牌缺少用户标识")

    return AuthenticatedUser(
        user_id=int(uid),
        username=username,
        role=role,
        raw_claims=claims,
    )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AuthenticatedUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("请先登录")
    return decode_access_token(credentials.credentials)


async def get_optional_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AuthenticatedUser | None:
    if credentials is None or credentials.scheme.lower() != "bearer":
        return None
    try:
        return decode_access_token(credentials.credentials)
    except UnauthorizedError:
        return None


async def require_customer(user: AuthenticatedUser = Depends(get_current_user)) -> AuthenticatedUser:
    if user.role != "customer":
        raise ForbiddenError("仅买家账号可执行此操作")
    return user


async def require_merchant(user: AuthenticatedUser = Depends(get_current_user)) -> AuthenticatedUser:
    if user.role != "merchant":
        raise ForbiddenError("仅商家账号可执行此操作")
    return user


async def require_admin(user: AuthenticatedUser = Depends(get_current_user)) -> AuthenticatedUser:
    if user.role != "admin":
        raise ForbiddenError("仅管理员可执行此操作")
    return user
