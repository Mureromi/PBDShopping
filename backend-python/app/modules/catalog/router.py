from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.exceptions import NotFoundError
from app.core.security import AuthenticatedUser, require_merchant
from app.modules.catalog.schemas import (
    CategoryV1Response,
    LegacyProductInfo,
    ProductDetailV1Response,
    ProductSkuV1,
    ProductSummaryV1Response,
    SkuCreateRequest,
    SkuUpdateRequest,
    SpecSearchRequest,
)
from app.modules.catalog.service import (
    create_merchant_sku,
    get_product_by_id,
    get_products_by_category,
    get_sku_detail,
    legacy_search_products_by_name,
    list_categories_with_counts,
    list_product_skus,
    search_skus_by_specs,
    to_legacy_product,
    to_v1_detail,
    to_v1_summary,
    update_merchant_sku,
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


@v1_router.get("/products/{product_id}/skus", response_model=list[ProductSkuV1])
async def v1_list_product_skus(
    product_id: int,
    db: AsyncSession = Depends(get_db),
) -> list[ProductSkuV1]:
    return await list_product_skus(db, product_id)


@v1_router.get("/skus/{sku_id}", response_model=ProductSkuV1)
async def v1_get_sku_detail(
    sku_id: int,
    db: AsyncSession = Depends(get_db),
) -> ProductSkuV1:
    return await get_sku_detail(db, sku_id)


@v1_router.post("/skus/search-by-specs", response_model=list[ProductSkuV1])
async def v1_search_skus_by_specs(
    req: SpecSearchRequest,
    db: AsyncSession = Depends(get_db),
) -> list[ProductSkuV1]:
    return await search_skus_by_specs(db, req)


# Merchant SPU/SKU management routes.
merchant_catalog_router = APIRouter(prefix="/api/v1/merchant", tags=["merchant-catalog-v1"])


@merchant_catalog_router.post(
    "/products/{product_id}/skus",
    response_model=ProductSkuV1,
    status_code=status.HTTP_201_CREATED,
)
async def merchant_create_sku(
    product_id: int,
    req: SkuCreateRequest,
    user: AuthenticatedUser = Depends(require_merchant),
    db: AsyncSession = Depends(get_db),
) -> ProductSkuV1:
    assert user.merchant_id is not None
    return await create_merchant_sku(db, merchant_id=user.merchant_id, product_id=product_id, req=req)


@merchant_catalog_router.put("/skus/{sku_id}", response_model=ProductSkuV1)
async def merchant_update_sku(
    sku_id: int,
    req: SkuUpdateRequest,
    user: AuthenticatedUser = Depends(require_merchant),
    db: AsyncSession = Depends(get_db),
) -> ProductSkuV1:
    assert user.merchant_id is not None
    return await update_merchant_sku(db, merchant_id=user.merchant_id, sku_id=sku_id, req=req)
