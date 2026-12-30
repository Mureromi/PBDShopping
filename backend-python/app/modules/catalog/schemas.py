from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class LegacyProductInfo(BaseModel):
    """Compatibility response mirroring com.pbdcompany.dto.response.ProductInfoResponse."""

    productId: int
    categoryId: int
    categoryName: str | None = None
    merchantId: int
    productName: str
    description: str
    # Legacy contract expects numeric price; converted via Decimal at boundary.
    price: float
    images: list[str] = Field(default_factory=list)


class CategoryV1Response(BaseModel):
    category_id: int
    category_name: str
    description: str | None = None
    product_count: int = 0


class ProductSpecV1(BaseModel):
    key: str
    value: str
    verified: bool
    source_note: str


class ProductSkuV1(BaseModel):
    sku_id: int
    product_id: int
    sku_code: str
    sku_name: str
    spec_combination: dict[str, str]
    spec_fingerprint: str
    price: str
    price_cents: int
    available: int
    reserved: int
    sold: int
    in_stock: bool
    is_default: bool
    is_active: bool
    version: int


class SpecSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    specs: dict[str, str] = Field(min_length=1)
    product_id: int | None = Field(default=None, gt=0)
    category_id: int | None = Field(default=None, gt=0)
    in_stock_only: bool = False
    max_price_cents: int | None = Field(default=None, ge=0)
    limit: int = Field(default=20, ge=1, le=100)


class SkuCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    sku_code: str | None = Field(default=None, min_length=2, max_length=64)
    sku_name: str | None = Field(default=None, min_length=1, max_length=255)
    spec_combination: dict[str, str] = Field(min_length=1)
    price_cents: int = Field(ge=0)
    available: int = Field(default=0, ge=0)
    is_default: bool = False
    is_active: bool = True


class SkuUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    sku_name: str | None = Field(default=None, min_length=1, max_length=255)
    spec_combination: dict[str, str] | None = None
    price_cents: int | None = Field(default=None, ge=0)
    available: int | None = Field(default=None, ge=0)
    is_default: bool | None = None
    is_active: bool | None = None


class ProductSummaryV1Response(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    product_id: int
    category_id: int
    category_name: str | None = None
    merchant_id: int
    product_name: str
    description: str
    price: str  # Exact 2-decimal CNY string
    is_active: bool
    available: int
    in_stock: bool
    images: list[str] = Field(default_factory=list)


class ProductDetailV1Response(ProductSummaryV1Response):
    reserved: int
    version: int
    spu_code: str | None = None
    brand: str | None = None
    spec_dimensions: dict[str, list[str]] | None = None
    specs: list[ProductSpecV1] = Field(default_factory=list)
    skus: list[ProductSkuV1] = Field(default_factory=list)
