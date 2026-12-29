from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=128)
    role: Literal["customer", "merchant", "admin"] | None = Field(
        default=None,
        description="可选：显式指定登录角色（customer / merchant / admin）；省略时按客户->商家->管理员顺序匹配",
    )


class AuthUserInfo(BaseModel):
    user_id: int
    username: str
    role: Literal["customer", "merchant", "admin"]
    display_name: str
    balance: str | None = None  # 2-decimal CNY string for customer only


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: AuthUserInfo
    trace_id: str
