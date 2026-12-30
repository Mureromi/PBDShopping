from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class UserAddressCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    recipient_name: str = Field(min_length=1, max_length=80)
    phone: str = Field(min_length=5, max_length=30)
    province: str = Field(min_length=1, max_length=64)
    city: str = Field(min_length=1, max_length=64)
    district: str = Field(default="", max_length=64)
    detail_address: str = Field(min_length=1, max_length=255)
    postal_code: str | None = Field(default=None, max_length=20)
    label: str | None = Field(default=None, max_length=32)
    is_default: bool = False


class UserAddressUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    recipient_name: str | None = Field(default=None, min_length=1, max_length=80)
    phone: str | None = Field(default=None, min_length=5, max_length=30)
    province: str | None = Field(default=None, min_length=1, max_length=64)
    city: str | None = Field(default=None, min_length=1, max_length=64)
    district: str | None = Field(default=None, max_length=64)
    detail_address: str | None = Field(default=None, min_length=1, max_length=255)
    postal_code: str | None = Field(default=None, max_length=20)
    label: str | None = Field(default=None, max_length=32)
    is_default: bool | None = None


class UserAddressOut(BaseModel):
    address_id: int
    user_id: int
    recipient_name: str
    phone: str
    province: str
    city: str
    district: str
    detail_address: str
    postal_code: str | None = None
    label: str | None = None
    is_default: bool
    created_at: str
    updated_at: str


class MerchantProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    store_name: str | None = Field(default=None, min_length=1, max_length=160)
    contact_phone: str | None = Field(default=None, max_length=30)
    business_address: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=1000)


class MerchantProfileOut(BaseModel):
    merchant_id: int
    owner_user_id: int
    store_name: str
    store_slug: str
    status: str
    contact_phone: str | None = None
    business_address: str | None = None
    description: str
    rating: str
    created_at: str
    updated_at: str


class AdminUserOut(BaseModel):
    user_id: int
    username: str
    display_name: str
    email: str | None = None
    phone: str | None = None
    status: str
    roles: list[str]
    legacy_customer_id: int | None = None
    legacy_merchant_id: int | None = None
    legacy_admin_id: int | None = None
    created_at: str


class AdminRoleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role_code: Literal["customer", "merchant", "admin"]
    action: Literal["grant", "revoke"]


class AdminStatusUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ACTIVE", "DISABLED", "LOCKED"]
