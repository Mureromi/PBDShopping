from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import NotFoundError
from app.modules.catalog.schemas import (
    CategoryV1Response,
    LegacyProductInfo,
    ProductDetailV1Response,
    ProductSummaryV1Response,
)
from app.modules.catalog.service import (
    get_product_by_id,
    get_products_by_category,
    legacy_search_products_by_name,
    list_categories_with_counts,
    to_legacy_product,
    to_v1_detail,
    to_v1_summary,
)

# Legacy compatibility routes preserving original GET response shapes.
compat_router = APIRouter(prefix="/api/merchant/product", tags=["catalog-compat"])


@compat_router.get("/category/{category_id}", response_model=list[LegacyProductInfo])
async def compat_get_products_by_category(
    category_id: int,
    db: AsyncSession = Depends(get_db),
) -> list[LegacyProductInfo]:
    products = await get_products_by_category(db, category_id)
    return [to_legacy_product(p) for p in products]


@compat_router.get("/detail/{product_id}", response_model=LegacyProductInfo)
async def compat_get_product_detail(
    product_id: int,
    db: AsyncSession = Depends(get_db),
) -> LegacyProductInfo:
    product = await get_product_by_id(db, product_id)
    if product is None:
        # Difference vs legacy Java (which threw RuntimeException): return unified 404 body.
        raise NotFoundError("商品不存在")
    return to_legacy_product(product)


@compat_router.get("/search", response_model=list[LegacyProductInfo])
async def compat_search_products(
    keyword: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
) -> list[LegacyProductInfo]:
    products = await legacy_search_products_by_name(db, keyword)
    return [to_legacy_product(p) for p in products]


# New v1 catalog routes.
v1_router = APIRouter(prefix="/api/v1/catalog", tags=["catalog-v1"])


@v1_router.get("/categories", response_model=list[CategoryV1Response])
async def v1_list_categories(
    db: AsyncSession = Depends(get_db),
) -> list[CategoryV1Response]:
    return await list_categories_with_counts(db)


@v1_router.get("/categories/{category_id}/products", response_model=list[ProductSummaryV1Response])
async def v1_get_category_products(
    category_id: int,
    db: AsyncSession = Depends(get_db),
) -> list[ProductSummaryV1Response]:
    products = await get_products_by_category(db, category_id)
    return [to_v1_summary(p) for p in products]


@v1_router.get("/products/{product_id}", response_model=ProductDetailV1Response)
async def v1_get_product_detail(
    product_id: int,
    db: AsyncSession = Depends(get_db),
) -> ProductDetailV1Response:
    product = await get_product_by_id(db, product_id)
    if product is None:
        raise NotFoundError("商品不存在")
    return to_v1_detail(product)
