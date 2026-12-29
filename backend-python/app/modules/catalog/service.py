from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.money import cents_to_yuan_float, cents_to_yuan_str
from app.models.entities import Product, ProductCategory
from app.modules.catalog.schemas import (
    CategoryV1Response,
    LegacyProductInfo,
    ProductDetailV1Response,
    ProductSpecV1,
    ProductSummaryV1Response,
)


def _clean_images(product: Product) -> list[str]:
    return [img.image.strip() for img in (product.images or []) if img.image and img.image.strip()]


def to_legacy_product(product: Product) -> LegacyProductInfo:
    return LegacyProductInfo(
        productId=product.product_id,
        categoryId=product.category_id,
        categoryName=product.category.category_name if product.category else None,
        merchantId=product.merchant_id,
        productName=product.product_name,
        description=product.description or "",
        price=cents_to_yuan_float(product.price),
        images=_clean_images(product),
    )


def to_v1_summary(product: Product) -> ProductSummaryV1Response:
    available = product.inventory.available if product.inventory else 0
    return ProductSummaryV1Response(
        product_id=product.product_id,
        category_id=product.category_id,
        category_name=product.category.category_name if product.category else None,
        merchant_id=product.merchant_id,
        product_name=product.product_name,
        description=product.description or "",
        price=cents_to_yuan_str(product.price),
        is_active=bool(product.is_active),
        available=available,
        in_stock=bool(product.is_active) and available > 0,
        images=_clean_images(product),
    )


def to_v1_detail(product: Product) -> ProductDetailV1Response:
    available = product.inventory.available if product.inventory else 0
    reserved = product.inventory.reserved if product.inventory else 0
    specs = [
        ProductSpecV1(
            key=s.spec_key,
            value=s.spec_value,
            verified=bool(s.verified),
            source_note=s.source_note,
        )
        for s in sorted(product.specs or [], key=lambda x: x.spec_id)
    ]
    return ProductDetailV1Response(
        product_id=product.product_id,
        category_id=product.category_id,
        category_name=product.category.category_name if product.category else None,
        merchant_id=product.merchant_id,
        product_name=product.product_name,
        description=product.description or "",
        price=cents_to_yuan_str(product.price),
        is_active=bool(product.is_active),
        available=available,
        reserved=reserved,
        in_stock=bool(product.is_active) and available > 0,
        version=product.version,
        images=_clean_images(product),
        specs=specs,
    )


def _product_load_options():
    return (
        selectinload(Product.category),
        selectinload(Product.images),
        selectinload(Product.inventory),
        selectinload(Product.specs),
    )


async def list_categories_with_counts(db: AsyncSession) -> list[CategoryV1Response]:
    count_subq = (
        select(Product.category_id, func.count(Product.product_id).label("cnt"))
        .where(Product.is_active.is_(True))
        .group_by(Product.category_id)
        .subquery()
    )
    stmt = (
        select(ProductCategory, func.coalesce(count_subq.c.cnt, 0))
        .outerjoin(count_subq, ProductCategory.category_id == count_subq.c.category_id)
        .order_by(ProductCategory.category_id.asc())
    )
    rows = (await db.execute(stmt)).all()
    return [
        CategoryV1Response(
            category_id=cat.category_id,
            category_name=cat.category_name,
            description=cat.description,
            product_count=int(cnt),
        )
        for cat, cnt in rows
    ]


async def get_products_by_category(db: AsyncSession, category_id: int) -> list[Product]:
    stmt = (
        select(Product)
        .where(Product.category_id == category_id, Product.is_active.is_(True))
        .options(*_product_load_options())
        .order_by(Product.product_id.asc())
    )
    return list((await db.execute(stmt)).scalars().all())


async def get_product_by_id(db: AsyncSession, product_id: int) -> Product | None:
    stmt = (
        select(Product)
        .where(Product.product_id == product_id)
        .options(*_product_load_options())
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def legacy_search_products_by_name(db: AsyncSession, keyword: str) -> list[Product]:
    """Faithfully mirrors legacy ProductMapper.xml findByNameLike (name-only LIKE)."""
    kw = (keyword or "").strip()
    if not kw:
        return []
    pattern = f"%{kw}%"
    stmt = (
        select(Product)
        .where(Product.is_active.is_(True), Product.product_name.like(pattern))
        .options(*_product_load_options())
        .order_by(Product.product_id.asc())
    )
    return list((await db.execute(stmt)).scalars().all())
