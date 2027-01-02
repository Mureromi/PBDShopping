from __future__ import annotations

import secrets

from fastapi import status
from sqlalchemy import and_, bindparam, func, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import AppError, ForbiddenError, NotFoundError
from app.core.money import cents_to_yuan_float, cents_to_yuan_str
from app.models.entities import (
    Inventory,
    InventoryLedger,
    MerchantProfile,
    Product,
    ProductCategory,
    ProductSku,
)
from app.modules.catalog.schemas import (
    CategoryV1Response,
    LegacyProductInfo,
    ProductDetailV1Response,
    ProductSkuV1,
    ProductSpecV1,
    ProductSummaryV1Response,
    SkuCreateRequest,
    SkuUpdateRequest,
    SpecSearchRequest,
)
from app.modules.catalog.spec_utils import (
    build_spec_dimensions,
    canonical_spec_fingerprint,
    format_spec_combination,
    normalize_spec_combination,
)


def _clean_images(product: Product) -> list[str]:
    return [img.image.strip() for img in (product.images or []) if img.image and img.image.strip()]


def to_sku_v1(sku: ProductSku) -> ProductSkuV1:
    return ProductSkuV1(
        sku_id=int(sku.sku_id),
        product_id=int(sku.product_id),
        sku_code=sku.sku_code,
        sku_name=sku.sku_name,
        spec_combination=dict(sku.spec_combination or {}),
        spec_fingerprint=sku.spec_fingerprint,
        price=cents_to_yuan_str(sku.price_cents),
        price_cents=int(sku.price_cents),
        available=int(sku.available),
        reserved=int(sku.reserved),
        sold=int(sku.sold),
        in_stock=bool(sku.is_active) and int(sku.available) > 0,
        is_default=bool(sku.is_default),
        is_active=bool(sku.is_active),
        version=int(sku.version),
    )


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
    skus = [
        to_sku_v1(s)
        for s in sorted(product.skus or [], key=lambda x: (not bool(x.is_default), int(x.sku_id)))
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
        spu_code=product.spu_code,
        brand=product.brand,
        spec_dimensions=product.spec_dimensions,
        images=_clean_images(product),
        specs=specs,
        skus=skus,
    )


def _product_load_options():
    return (
        selectinload(Product.category),
        selectinload(Product.images),
        selectinload(Product.inventory),
        selectinload(Product.specs),
        selectinload(Product.skus),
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


async def list_product_skus(db: AsyncSession, product_id: int) -> list[ProductSkuV1]:
    prod = await db.get(Product, product_id)
    if prod is None:
        raise NotFoundError("商品不存在")
    rows = (
        (
            await db.execute(
                select(ProductSku)
                .where(ProductSku.product_id == product_id)
                .order_by(ProductSku.is_default.desc(), ProductSku.sku_id.asc())
            )
        )
        .scalars()
        .all()
    )
    return [to_sku_v1(s) for s in rows]


async def get_sku_detail(db: AsyncSession, sku_id: int) -> ProductSkuV1:
    sku = await db.get(ProductSku, sku_id)
    if sku is None:
        raise NotFoundError("SKU 不存在")
    return to_sku_v1(sku)


async def search_skus_by_specs(db: AsyncSession, req: SpecSearchRequest) -> list[ProductSkuV1]:
    cleaned_specs = {
        str(k).strip(): str(v).strip()
        for k, v in req.specs.items()
        if str(k).strip() and str(v).strip()
    }
    if not cleaned_specs:
        raise AppError(
            code="INVALID_SPEC_FILTER",
            message="请提供至少一项有效的规格键值",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    is_pg = db.get_bind().dialect.name == "postgresql"
    stmt = (
        select(ProductSku)
        .join(Product, Product.product_id == ProductSku.product_id)
        .where(ProductSku.is_active.is_(True), Product.is_active.is_(True))
    )
    if req.product_id is not None:
        stmt = stmt.where(ProductSku.product_id == req.product_id)
    if req.category_id is not None:
        stmt = stmt.where(Product.category_id == req.category_id)
    if req.in_stock_only:
        stmt = stmt.where(ProductSku.available > 0)
    if req.max_price_cents is not None:
        stmt = stmt.where(ProductSku.price_cents <= req.max_price_cents)
    if is_pg:
        stmt = stmt.where(
            ProductSku.spec_combination.op("@>")(
                bindparam("spec_filter", value=cleaned_specs, type_=JSONB())
            )
        )
    stmt = stmt.order_by(ProductSku.price_cents.asc(), ProductSku.sku_id.asc())
    if is_pg:
        stmt = stmt.limit(req.limit)

    rows = list((await db.execute(stmt)).scalars().all())
    if not is_pg:
        rows = [
            s
            for s in rows
            if all(str((s.spec_combination or {}).get(k)) == v for k, v in cleaned_specs.items())
        ][: req.limit]
    return [to_sku_v1(s) for s in rows]


async def _refresh_product_spec_dimensions(db: AsyncSession, product: Product) -> None:
    active_specs = (
        await db.execute(
            select(ProductSku.spec_combination).where(
                ProductSku.product_id == product.product_id,
                ProductSku.is_active.is_(True),
            )
        )
    ).scalars().all()
    product.spec_dimensions = build_spec_dimensions(list(active_specs)) if active_specs else {}


async def _ensure_active_merchant(db: AsyncSession, merchant_id: int) -> None:
    mp = await db.get(MerchantProfile, merchant_id)
    if mp is not None and mp.status != "ACTIVE":
        raise AppError(
            code="MERCHANT_NOT_ACTIVE",
            message=f"店铺当前状态为 {mp.status}，无法管理商品 SKU",
            status_code=status.HTTP_403_FORBIDDEN,
        )


async def create_merchant_sku(
    db: AsyncSession, *, merchant_id: int, product_id: int, req: SkuCreateRequest
) -> ProductSkuV1:
    await _ensure_active_merchant(db, merchant_id)
    is_pg = db.get_bind().dialect.name != "sqlite"
    prod_stmt = (
        select(Product)
        .where(Product.product_id == product_id)
        .execution_options(populate_existing=True)
    )
    if is_pg:
        prod_stmt = prod_stmt.with_for_update(key_share=True)
    prod = (await db.execute(prod_stmt)).scalar_one_or_none()
    if prod is None:
        raise NotFoundError("商品不存在")
    if int(prod.merchant_id) != merchant_id:
        raise ForbiddenError("无权管理其他商家的商品 SKU")

    if is_pg:
        # Lock existing SKUs in sku_id ASC order to stay deadlock-free against trade paths.
        await db.execute(
            select(ProductSku.sku_id)
            .where(ProductSku.product_id == product_id)
            .order_by(ProductSku.sku_id.asc())
            .with_for_update(key_share=True)
        )

    norm_spec = normalize_spec_combination(req.spec_combination)
    spec_fp = canonical_spec_fingerprint(norm_spec)
    dup = (
        await db.execute(
            select(ProductSku.sku_id).where(
                ProductSku.product_id == product_id,
                ProductSku.spec_fingerprint == spec_fp,
            )
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise AppError(
            code="DUPLICATE_SKU_SPEC",
            message="该商品已存在相同规格组合的 SKU",
            status_code=status.HTTP_409_CONFLICT,
            details={"product_id": product_id, "spec_fingerprint": spec_fp},
        )

    sku_code = (
        req.sku_code.strip()
        if req.sku_code and req.sku_code.strip()
        else f"SKU-{product_id:06d}-{secrets.token_hex(3).upper()}"
    )
    label = format_spec_combination(norm_spec)
    sku_name = (req.sku_name.strip() if req.sku_name else f"{prod.product_name}（{label}）")[:255]

    if req.is_default:
        await db.execute(
            update(ProductSku)
            .where(and_(ProductSku.product_id == product_id, ProductSku.is_default.is_(True)))
            .values(is_default=False)
        )
        await db.flush()

    sku = ProductSku(
        product_id=product_id,
        sku_code=sku_code,
        sku_name=sku_name,
        spec_combination=norm_spec,
        spec_fingerprint=spec_fp,
        price_cents=int(req.price_cents),
        available=int(req.available),
        reserved=0,
        sold=0,
        is_default=bool(req.is_default),
        is_active=bool(req.is_active),
        version=1,
    )
    db.add(sku)
    if int(req.available) > 0:
        inv = await db.get(Inventory, product_id)
        if inv is None:
            db.add(Inventory(product_id=product_id, available=int(req.available), reserved=0, sold=0))
        else:
            await db.execute(
                update(Inventory)
                .where(Inventory.product_id == product_id)
                .values(available=Inventory.available + int(req.available))
            )
    if req.is_default:
        prod.price = int(req.price_cents)
    await db.flush()
    if int(req.available) > 0:
        db.add(
            InventoryLedger(
                product_id=product_id,
                sku_id=int(sku.sku_id),
                event_type="MERCHANT_ADJUST",
                delta_available=int(req.available),
                delta_reserved=0,
                delta_sold=0,
                after_available=int(sku.available),
                after_reserved=0,
                after_sold=0,
                actor_type="merchant",
                actor_id=merchant_id,
                idempotency_ref=f"merchant:{merchant_id}:sku_create:{int(sku.sku_id)}",
                note=f"商家创建 SKU {sku.sku_code} 初始库存",
            )
        )
    await _refresh_product_spec_dimensions(db, prod)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise AppError(
            code="DUPLICATE_SKU_SPEC",
            message="SKU 编码或规格组合已存在",
            status_code=status.HTTP_409_CONFLICT,
        ) from exc
    await db.refresh(sku)
    return to_sku_v1(sku)


async def update_merchant_sku(
    db: AsyncSession, *, merchant_id: int, sku_id: int, req: SkuUpdateRequest
) -> ProductSkuV1:
    await _ensure_active_merchant(db, merchant_id)
    # Enforce global lock ordering: Product -> ALL ProductSkus (sku_id ASC) -> Inventory on PostgreSQL.
    sku_pid = (
        await db.execute(select(ProductSku.product_id).where(ProductSku.sku_id == sku_id))
    ).scalar_one_or_none()
    if sku_pid is None:
        raise NotFoundError("SKU 不存在")

    is_pg = db.get_bind().dialect.name != "sqlite"
    prod_stmt = (
        select(Product)
        .where(Product.product_id == int(sku_pid))
        .execution_options(populate_existing=True)
    )
    if is_pg:
        prod_stmt = prod_stmt.with_for_update(key_share=True)
    prod = (await db.execute(prod_stmt)).scalar_one_or_none()
    if prod is None:
        raise NotFoundError("商品不存在")
    if int(prod.merchant_id) != merchant_id:
        raise ForbiddenError("无权修改其他商家的商品 SKU")

    sku_rows_stmt = (
        select(ProductSku)
        .where(ProductSku.product_id == int(sku_pid))
        .order_by(ProductSku.sku_id.asc())
        .execution_options(populate_existing=True)
    )
    if is_pg:
        sku_rows_stmt = sku_rows_stmt.with_for_update(key_share=True)
    product_skus = list((await db.execute(sku_rows_stmt)).scalars().all())
    sku = next((s for s in product_skus if int(s.sku_id) == int(sku_id)), None)
    if sku is None:
        raise NotFoundError("SKU 不存在")

    if req.spec_combination is not None:
        norm_spec = normalize_spec_combination(req.spec_combination)
        spec_fp = canonical_spec_fingerprint(norm_spec)
        if spec_fp != sku.spec_fingerprint:
            dup = next(
                (s for s in product_skus if s.spec_fingerprint == spec_fp and int(s.sku_id) != int(sku.sku_id)),
                None,
            )
            if dup is not None:
                raise AppError(
                    code="DUPLICATE_SKU_SPEC",
                    message="该商品已存在相同规格组合的 SKU",
                    status_code=status.HTTP_409_CONFLICT,
                )
            sku.spec_combination = norm_spec
            sku.spec_fingerprint = spec_fp

    if req.sku_name is not None:
        sku.sku_name = req.sku_name.strip()
    if req.price_cents is not None:
        sku.price_cents = int(req.price_cents)
    if req.is_active is not None:
        sku.is_active = bool(req.is_active)
    if req.is_default is True and not sku.is_default:
        await db.execute(
            update(ProductSku)
            .where(and_(ProductSku.product_id == sku.product_id, ProductSku.is_default.is_(True)))
            .values(is_default=False)
        )
        await db.flush()
        sku.is_default = True
    elif req.is_default is False and sku.is_default:
        raise AppError(
            code="CANNOT_UNSET_DEFAULT_SKU",
            message="至少保留一个默认规格 SKU，请将其他规格设为默认以替换",
            status_code=status.HTTP_409_CONFLICT,
        )

    if req.is_default is True or (sku.is_default and req.price_cents is not None):
        prod.price = int(sku.price_cents)

    delta_applied = False
    if req.available is not None:
        delta = int(req.available) - int(sku.available)
        if delta != 0:
            sku_upd = await db.execute(
                update(ProductSku)
                .where(and_(ProductSku.sku_id == int(sku.sku_id), ProductSku.available + delta >= 0))
                .values(
                    available=ProductSku.available + delta,
                    version=ProductSku.version + 1,
                )
                .returning(
                    ProductSku.available,
                    ProductSku.reserved,
                    ProductSku.sold,
                    ProductSku.version,
                )
                .execution_options(synchronize_session=False)
            )
            sku_after = sku_upd.first()
            if sku_after is None:
                await db.rollback()
                raise AppError(
                    code="INVENTORY_CONSERVATION_ERROR",
                    message="SKU 可售库存不足以扣减对应数量",
                    status_code=status.HTTP_409_CONFLICT,
                )
            if delta < 0:
                upd_inv = await db.execute(
                    update(Inventory)
                    .where(and_(Inventory.product_id == sku.product_id, Inventory.available >= -delta))
                    .values(available=Inventory.available + delta)
                )
                if upd_inv.rowcount != 1:
                    await db.rollback()
                    raise AppError(
                        code="INVENTORY_CONSERVATION_ERROR",
                        message="总可售库存不足以扣减对应数量",
                        status_code=status.HTTP_409_CONFLICT,
                    )
            else:
                upd_inv = await db.execute(
                    update(Inventory)
                    .where(Inventory.product_id == sku.product_id)
                    .values(available=Inventory.available + delta)
                )
                if upd_inv.rowcount != 1:
                    db.add(
                        Inventory(
                            product_id=int(sku.product_id),
                            available=delta,
                            reserved=0,
                            sold=0,
                        )
                    )
            after_avail, after_resv, after_sold, after_ver = (
                int(sku_after[0]),
                int(sku_after[1]),
                int(sku_after[2]),
                int(sku_after[3]),
            )
            db.add(
                InventoryLedger(
                    product_id=int(sku.product_id),
                    sku_id=int(sku.sku_id),
                    event_type="MERCHANT_ADJUST",
                    delta_available=delta,
                    delta_reserved=0,
                    delta_sold=0,
                    after_available=after_avail,
                    after_reserved=after_resv,
                    after_sold=after_sold,
                    actor_type="merchant",
                    actor_id=merchant_id,
                    idempotency_ref=f"merchant:{merchant_id}:sku_upd:{int(sku.sku_id)}:v{after_ver}:{secrets.token_hex(4)}",
                    note=f"商家调整 SKU {sku.sku_code} 库存 ({delta:+d})",
                )
            )
            delta_applied = True

    if not delta_applied:
        sku.version = int(sku.version) + 1
    await db.flush()
    await _refresh_product_spec_dimensions(db, prod)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise AppError(
            code="DUPLICATE_SKU_SPEC",
            message="SKU 规格组合或默认标记冲突",
            status_code=status.HTTP_409_CONFLICT,
        ) from exc
    await db.refresh(sku)
    return to_sku_v1(sku)
