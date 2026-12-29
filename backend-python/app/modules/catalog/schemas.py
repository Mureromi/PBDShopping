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
    specs: list[ProductSpecV1] = Field(default_factory=list)
