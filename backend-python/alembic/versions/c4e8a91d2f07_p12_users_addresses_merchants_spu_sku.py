"""p12_users_addresses_merchants_spu_sku

Revision ID: c4e8a91d2f07
Revises: b7c9e2f4a108
Create Date: 2026-12-30 10:00:00.000000

"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4e8a91d2f07"
down_revision: str | None = "b7c9e2f4a108"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DEFAULT_SPEC_DICT = {"规格": "默认规格"}
_DEFAULT_SPEC_JSON = json.dumps(_DEFAULT_SPEC_DICT, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
_DEFAULT_SPEC_FP = hashlib.sha256(_DEFAULT_SPEC_JSON.encode("utf-8")).hexdigest()


def _sync_pg_seq(bind: sa.engine.Connection, table_name: str, pk_col: str) -> None:
    count = int(bind.execute(sa.text(f'SELECT COUNT(*) FROM "{table_name}"')).scalar_one())
    if count > 0:
        bind.execute(
            sa.text(
                f"SELECT setval("
                f"pg_get_serial_sequence('{table_name}', '{pk_col}'), "
                f'(SELECT MAX("{pk_col}") FROM "{table_name}"), true)'
            )
        )


def _unique_username(desired: str, taken: set[str], suffix: str) -> str:
    candidate = desired.strip() or suffix
    if candidate not in taken:
        taken.add(candidate)
        return candidate
    alt = f"{candidate}_{suffix}"[:100]
    counter = 1
    while alt in taken:
        alt = f"{candidate}_{suffix}_{counter}"[:100]
        counter += 1
    taken.add(alt)
    return alt


def _backfill_existing_data(bind: sa.engine.Connection, is_pg: bool) -> None:
    # 1. Backfill legacy customer, merchant, admin into users + user_roles + merchant_profiles
    taken_usernames = {
        str(r[0]) for r in bind.execute(sa.text("SELECT username FROM users")).all()
    }
    user_by_cust = {
        int(r[0]): int(r[1])
        for r in bind.execute(
            sa.text("SELECT legacy_customer_id, user_id FROM users WHERE legacy_customer_id IS NOT NULL")
        ).all()
    }
    user_by_merch = {
        int(r[0]): int(r[1])
        for r in bind.execute(
            sa.text("SELECT legacy_merchant_id, user_id FROM users WHERE legacy_merchant_id IS NOT NULL")
        ).all()
    }
    user_by_admin = {
        int(r[0]): int(r[1])
        for r in bind.execute(
            sa.text("SELECT legacy_admin_id, user_id FROM users WHERE legacy_admin_id IS NOT NULL")
        ).all()
    }

    def _insert_user(
        *,
        username: str,
        password_hash: str,
        display_name: str,
        phone: str | None,
        avatar_url: str | None,
        legacy_customer_id: int | None = None,
        legacy_merchant_id: int | None = None,
        legacy_admin_id: int | None = None,
    ) -> int:
        res = bind.execute(
            sa.text(
                """
                INSERT INTO users (
                    username, password_hash, display_name, phone, avatar_url, status,
                    legacy_customer_id, legacy_merchant_id, legacy_admin_id
                ) VALUES (
                    :username, :password_hash, :display_name, :phone, :avatar_url, 'ACTIVE',
                    :legacy_customer_id, :legacy_merchant_id, :legacy_admin_id
                ) RETURNING user_id
                """
                if is_pg
                else """
                INSERT INTO users (
                    username, password_hash, display_name, phone, avatar_url, status,
                    legacy_customer_id, legacy_merchant_id, legacy_admin_id
                ) VALUES (
                    :username, :password_hash, :display_name, :phone, :avatar_url, 'ACTIVE',
                    :legacy_customer_id, :legacy_merchant_id, :legacy_admin_id
                )
                """
            ),
            {
                "username": username,
                "password_hash": password_hash,
                "display_name": display_name,
                "phone": phone,
                "avatar_url": avatar_url,
                "legacy_customer_id": legacy_customer_id,
                "legacy_merchant_id": legacy_merchant_id,
                "legacy_admin_id": legacy_admin_id,
            },
        )
        if is_pg:
            return int(res.scalar_one())
        return int(res.lastrowid)

    def _ensure_role(uid: int, role_code: str) -> None:
        exists = bind.execute(
            sa.text("SELECT 1 FROM user_roles WHERE user_id = :uid AND role_code = :rc"),
            {"uid": uid, "rc": role_code},
        ).fetchone()
        if exists is None:
            bind.execute(
                sa.text("INSERT INTO user_roles (user_id, role_code) VALUES (:uid, :rc)"),
                {"uid": uid, "rc": role_code},
            )

    for cid, cname, pw, phone, avatar in bind.execute(
        sa.text('SELECT "CustomerID", "CustomerName", "Password", "PhoneNumber", "HeadPicture" FROM customer ORDER BY "CustomerID" ASC')
    ).all():
        cid_i = int(cid)
        uid = user_by_cust.get(cid_i)
        if uid is None:
            uname = _unique_username(str(cname), taken_usernames, f"c{cid_i}")
            uid = _insert_user(
                username=uname,
                password_hash=str(pw),
                display_name=str(cname),
                phone=str(phone) if phone else None,
                avatar_url=str(avatar) if avatar else None,
                legacy_customer_id=cid_i,
            )
            user_by_cust[cid_i] = uid
        _ensure_role(uid, "customer")

    existing_mp_ids = {
        int(r[0]) for r in bind.execute(sa.text("SELECT merchant_id FROM merchant_profiles")).all()
    }
    taken_store_names = {
        str(r[0]) for r in bind.execute(sa.text("SELECT store_name FROM merchant_profiles")).all()
    }
    for mid, mname, maddr, pw, phone, avatar in bind.execute(
        sa.text(
            'SELECT "MerchantID", "MerchantName", "MerchantAddress", "Password", "PhoneNumber", "HeadPicture" '
            'FROM merchant ORDER BY "MerchantID" ASC'
        )
    ).all():
        mid_i = int(mid)
        uid = user_by_merch.get(mid_i)
        if uid is None:
            uname = _unique_username(str(mname), taken_usernames, f"m{mid_i}")
            uid = _insert_user(
                username=uname,
                password_hash=str(pw),
                display_name=str(mname),
                phone=str(phone) if phone else None,
                avatar_url=str(avatar) if avatar else None,
                legacy_merchant_id=mid_i,
            )
            user_by_merch[mid_i] = uid
        _ensure_role(uid, "merchant")
        if mid_i not in existing_mp_ids:
            sname = _unique_username(str(mname), taken_store_names, f"store{mid_i}")
            bind.execute(
                sa.text(
                    """
                    INSERT INTO merchant_profiles (
                        merchant_id, owner_user_id, store_name, store_slug, status,
                        contact_phone, business_address, description, rating
                    ) VALUES (
                        :mid, :uid, :store_name, :store_slug, 'ACTIVE',
                        :phone, :addr, '', 5.00
                    )
                    """
                ),
                {
                    "mid": mid_i,
                    "uid": uid,
                    "store_name": sname,
                    "store_slug": f"merchant-{mid_i}",
                    "phone": str(phone) if phone else None,
                    "addr": str(maddr) if maddr else None,
                },
            )

    for aid, aname, pw in bind.execute(
        sa.text('SELECT "AdminID", "AdminName", "Password" FROM admin ORDER BY "AdminID" ASC')
    ).all():
        aid_i = int(aid)
        uid = user_by_admin.get(aid_i)
        if uid is None:
            uname = _unique_username(str(aname), taken_usernames, f"a{aid_i}")
            uid = _insert_user(
                username=uname,
                password_hash=str(pw),
                display_name=str(aname),
                phone=None,
                avatar_url=None,
                legacy_admin_id=aid_i,
            )
            user_by_admin[aid_i] = uid
        _ensure_role(uid, "admin")

    # 2. Backfill SPU code and default SKU row per existing product
    existing_sku_pids = {
        int(r[0]) for r in bind.execute(sa.text("SELECT DISTINCT product_id FROM product_skus")).all()
    }
    inv_map = {
        int(r[0]): (int(r[1]), int(r[2]), int(r[3]))
        for r in bind.execute(sa.text("SELECT product_id, available, reserved, sold FROM inventory")).all()
    }
    for pid, pname, price, is_active, spu_code in bind.execute(
        sa.text(
            'SELECT "ProductID", "ProductName", "Price", "IsActive", spu_code '
            'FROM product ORDER BY "ProductID" ASC'
        )
    ).all():
        pid_i = int(pid)
        if not spu_code:
            bind.execute(
                sa.text('UPDATE product SET spu_code = :sc WHERE "ProductID" = :pid'),
                {"sc": f"SPU-{pid_i:06d}", "pid": pid_i},
            )
        if pid_i not in existing_sku_pids:
            avail, resv, sold = inv_map.get(pid_i, (0, 0, 0))
            spec_expr = "CAST(:spec_json AS jsonb)" if is_pg else ":spec_json"
            bind.execute(
                sa.text(
                    f"""
                    INSERT INTO product_skus (
                        product_id, sku_code, sku_name, spec_combination, spec_fingerprint,
                        price_cents, available, reserved, sold, is_default, is_active, version
                    ) VALUES (
                        :pid, :sku_code, :sku_name, {spec_expr}, :spec_fp,
                        :price_cents, :available, :reserved, :sold, :is_default, :is_active, 1
                    )
                    """
                ),
                {
                    "pid": pid_i,
                    "sku_code": f"SKU-{pid_i:06d}-DEF",
                    "sku_name": f"{pname}（默认规格）"[:255],
                    "spec_json": _DEFAULT_SPEC_JSON,
                    "spec_fp": _DEFAULT_SPEC_FP,
                    "price_cents": int(price),
                    "available": avail,
                    "reserved": resv,
                    "sold": sold,
                    "is_default": True,
                    "is_active": bool(is_active),
                },
            )


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    json_type = postgresql.JSONB(astext_type=sa.Text()) if is_pg else sa.JSON()
    now_default = sa.text("CURRENT_TIMESTAMP")

    # 1. Create normalized tables
    op.create_table(
        "users",
        sa.Column("user_id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("username", sa.String(length=100), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("display_name", sa.String(length=120), nullable=False),
        sa.Column("email", sa.String(length=160), nullable=True),
        sa.Column("phone", sa.String(length=30), nullable=True),
        sa.Column("avatar_url", sa.String(length=500), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="ACTIVE"),
        sa.Column("legacy_customer_id", sa.Integer(), nullable=True),
        sa.Column("legacy_merchant_id", sa.Integer(), nullable=True),
        sa.Column("legacy_admin_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=now_default, nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=now_default, nullable=False),
        sa.CheckConstraint("status IN ('ACTIVE', 'DISABLED', 'LOCKED')", name="ck_users_status_valid"),
        sa.ForeignKeyConstraint(["legacy_admin_id"], ["admin.AdminID"]),
        sa.ForeignKeyConstraint(["legacy_customer_id"], ["customer.CustomerID"]),
        sa.ForeignKeyConstraint(["legacy_merchant_id"], ["merchant.MerchantID"]),
        sa.PrimaryKeyConstraint("user_id"),
        sa.UniqueConstraint("email"),
        sa.UniqueConstraint("legacy_admin_id"),
        sa.UniqueConstraint("legacy_customer_id"),
        sa.UniqueConstraint("legacy_merchant_id"),
    )
    op.create_index("ix_users_username", "users", ["username"], unique=True)
    op.create_index("ix_users_phone", "users", ["phone"], unique=False)

    op.create_table(
        "user_roles",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("role_code", sa.String(length=32), nullable=False),
        sa.Column("granted_at", sa.DateTime(), server_default=now_default, nullable=False),
        sa.CheckConstraint("role_code IN ('customer', 'merchant', 'admin')", name="ck_user_roles_code_valid"),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "role_code", name="uq_user_roles_user_role"),
    )
    op.create_index("ix_user_roles_user_id", "user_roles", ["user_id"], unique=False)

    op.create_table(
        "user_addresses",
        sa.Column("address_id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("recipient_name", sa.String(length=80), nullable=False),
        sa.Column("phone", sa.String(length=30), nullable=False),
        sa.Column("province", sa.String(length=64), nullable=False),
        sa.Column("city", sa.String(length=64), nullable=False),
        sa.Column("district", sa.String(length=64), nullable=False, server_default=""),
        sa.Column("detail_address", sa.String(length=255), nullable=False),
        sa.Column("postal_code", sa.String(length=20), nullable=True),
        sa.Column("label", sa.String(length=32), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(), server_default=now_default, nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=now_default, nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.user_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("address_id"),
    )
    op.create_index("ix_user_addresses_user_id", "user_addresses", ["user_id"], unique=False)

    op.create_table(
        "merchant_profiles",
        sa.Column("merchant_id", sa.Integer(), nullable=False),
        sa.Column("owner_user_id", sa.Integer(), nullable=False),
        sa.Column("store_name", sa.String(length=160), nullable=False),
        sa.Column("store_slug", sa.String(length=120), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="ACTIVE"),
        sa.Column("contact_phone", sa.String(length=30), nullable=True),
        sa.Column("business_address", sa.String(length=255), nullable=True),
        sa.Column("description", sa.String(length=1000), nullable=False, server_default=""),
        sa.Column("rating", sa.Numeric(precision=3, scale=2), nullable=False, server_default="5.00"),
        sa.Column("created_at", sa.DateTime(), server_default=now_default, nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=now_default, nullable=False),
        sa.CheckConstraint("status IN ('PENDING', 'ACTIVE', 'SUSPENDED')", name="ck_merchant_profiles_status_valid"),
        sa.CheckConstraint("rating >= 0 AND rating <= 5", name="ck_merchant_profiles_rating_range"),
        sa.ForeignKeyConstraint(["merchant_id"], ["merchant.MerchantID"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["owner_user_id"], ["users.user_id"]),
        sa.PrimaryKeyConstraint("merchant_id"),
        sa.UniqueConstraint("store_name"),
        sa.UniqueConstraint("store_slug"),
    )
    op.create_index("ix_merchant_profiles_owner_user_id", "merchant_profiles", ["owner_user_id"], unique=True)

    op.create_table(
        "product_skus",
        sa.Column("sku_id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("sku_code", sa.String(length=64), nullable=False),
        sa.Column("sku_name", sa.String(length=255), nullable=False),
        sa.Column("spec_combination", json_type, nullable=False),
        sa.Column("spec_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("price_cents", sa.Integer(), nullable=False),
        sa.Column("available", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reserved", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sold", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(), server_default=now_default, nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=now_default, nullable=False),
        sa.CheckConstraint("price_cents >= 0", name="ck_product_skus_price_non_neg"),
        sa.CheckConstraint("available >= 0", name="ck_product_skus_available_non_neg"),
        sa.CheckConstraint("reserved >= 0", name="ck_product_skus_reserved_non_neg"),
        sa.CheckConstraint("sold >= 0", name="ck_product_skus_sold_non_neg"),
        sa.CheckConstraint("version >= 1", name="ck_product_skus_version_pos"),
        sa.ForeignKeyConstraint(["product_id"], ["product.ProductID"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("sku_id"),
        sa.UniqueConstraint("sku_code"),
        sa.UniqueConstraint("product_id", "spec_fingerprint", name="uq_product_sku_spec_fp"),
    )
    op.create_index("ix_product_skus_product_id", "product_skus", ["product_id"], unique=False)
    op.create_index(
        "idx_product_skus_product_active",
        "product_skus",
        ["product_id", "is_active", "price_cents"],
        unique=False,
    )

    # 2. Alter existing tables backward-compatibly
    with op.batch_alter_table("product", schema=None) as batch_op:
        batch_op.add_column(sa.Column("spu_code", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("brand", sa.String(length=100), nullable=True))
        batch_op.add_column(sa.Column("spec_dimensions", json_type, nullable=True))
        batch_op.create_unique_constraint("uq_product_spu_code", ["spu_code"])
        batch_op.create_index("ix_product_brand", ["brand"], unique=False)

    inspector = sa.inspect(bind)
    cart_uqs = {uq["name"] for uq in inspector.get_unique_constraints("cartitem") if uq.get("name")}
    with op.batch_alter_table("cartitem", schema=None) as batch_op:
        batch_op.add_column(sa.Column("sku_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("cart_sku_key", sa.Integer(), nullable=False, server_default="0"))
        batch_op.create_foreign_key("fk_cartitem_sku_id", "product_skus", ["sku_id"], ["sku_id"])
        batch_op.create_index("ix_cartitem_sku_id", ["sku_id"], unique=False)
        if "idx_cart_product" in cart_uqs:
            batch_op.drop_constraint("idx_cart_product", type_="unique")
        batch_op.create_unique_constraint(
            "uq_cart_customer_product_sku",
            ["CustomerID", "ProductID", "cart_sku_key"],
        )

    with op.batch_alter_table("cart_confirmation", schema=None) as batch_op:
        batch_op.add_column(sa.Column("sku_id", sa.Integer(), nullable=True))
        batch_op.create_foreign_key("fk_cart_confirmation_sku_id", "product_skus", ["sku_id"], ["sku_id"])
        batch_op.create_index("ix_cart_confirmation_sku_id", ["sku_id"], unique=False)

    with op.batch_alter_table("orderitem", schema=None) as batch_op:
        batch_op.add_column(sa.Column("sku_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("sku_spec_snapshot", json_type, nullable=True))
        batch_op.create_foreign_key("fk_orderitem_sku_id", "product_skus", ["sku_id"], ["sku_id"])
        batch_op.create_index("ix_orderitem_sku_id", ["sku_id"], unique=False)

    with op.batch_alter_table("orders", schema=None) as batch_op:
        batch_op.add_column(sa.Column("shipping_address_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("shipping_address_snapshot", json_type, nullable=True))
        batch_op.create_foreign_key(
            "fk_orders_shipping_address_id",
            "user_addresses",
            ["shipping_address_id"],
            ["address_id"],
            ondelete="SET NULL",
        )

    # 3. Backfill existing legacy rows into unified identity & SPU/SKU tables
    _backfill_existing_data(bind, is_pg)

    # 4. PostgreSQL partial unique / JSONB GIN indexes & sequence sync
    if is_pg:
        op.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_user_addresses_one_default_pg "
            "ON user_addresses (user_id) WHERE is_default = true"
        )
        op.execute(
            "CREATE INDEX IF NOT EXISTS idx_product_skus_spec_gin "
            "ON product_skus USING gin (spec_combination jsonb_path_ops)"
        )
        op.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_product_skus_one_default_pg "
            "ON product_skus (product_id) WHERE is_default = true"
        )
        _sync_pg_seq(bind, "users", "user_id")
        _sync_pg_seq(bind, "user_roles", "id")
        _sync_pg_seq(bind, "user_addresses", "address_id")
        _sync_pg_seq(bind, "product_skus", "sku_id")


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    if is_pg:
        op.execute("DROP INDEX IF EXISTS uq_product_skus_one_default_pg")
        op.execute("DROP INDEX IF EXISTS idx_product_skus_spec_gin")
        op.execute("DROP INDEX IF EXISTS uq_user_addresses_one_default_pg")

    with op.batch_alter_table("orders", schema=None) as batch_op:
        batch_op.drop_constraint("fk_orders_shipping_address_id", type_="foreignkey")
        batch_op.drop_column("shipping_address_snapshot")
        batch_op.drop_column("shipping_address_id")

    with op.batch_alter_table("orderitem", schema=None) as batch_op:
        batch_op.drop_index("ix_orderitem_sku_id")
        batch_op.drop_constraint("fk_orderitem_sku_id", type_="foreignkey")
        batch_op.drop_column("sku_spec_snapshot")
        batch_op.drop_column("sku_id")

    with op.batch_alter_table("cart_confirmation", schema=None) as batch_op:
        batch_op.drop_index("ix_cart_confirmation_sku_id")
        batch_op.drop_constraint("fk_cart_confirmation_sku_id", type_="foreignkey")
        batch_op.drop_column("sku_id")

    # Deduplicate multi-SKU rows for the same (CustomerID, ProductID) before restoring idx_cart_product
    if is_pg:
        bind.execute(
            sa.text(
                """
                DELETE FROM cartitem a USING cartitem b
                WHERE a."CartItemID" > b."CartItemID"
                  AND a."CustomerID" = b."CustomerID"
                  AND a."ProductID" = b."ProductID"
                """
            )
        )
    else:
        bind.execute(
            sa.text(
                """
                DELETE FROM cartitem
                WHERE "CartItemID" NOT IN (
                    SELECT MIN("CartItemID") FROM cartitem GROUP BY "CustomerID", "ProductID"
                )
                """
            )
        )

    inspector = sa.inspect(bind)
    cart_uqs = {uq["name"] for uq in inspector.get_unique_constraints("cartitem") if uq.get("name")}
    with op.batch_alter_table("cartitem", schema=None) as batch_op:
        if "uq_cart_customer_product_sku" in cart_uqs:
            batch_op.drop_constraint("uq_cart_customer_product_sku", type_="unique")
        batch_op.drop_index("ix_cartitem_sku_id")
        batch_op.drop_constraint("fk_cartitem_sku_id", type_="foreignkey")
        batch_op.drop_column("cart_sku_key")
        batch_op.drop_column("sku_id")
        batch_op.create_unique_constraint("idx_cart_product", ["CustomerID", "ProductID"])

    with op.batch_alter_table("product", schema=None) as batch_op:
        batch_op.drop_index("ix_product_brand")
        batch_op.drop_constraint("uq_product_spu_code", type_="unique")
        batch_op.drop_column("spec_dimensions")
        batch_op.drop_column("brand")
        batch_op.drop_column("spu_code")

    op.drop_index("idx_product_skus_product_active", table_name="product_skus")
    op.drop_index("ix_product_skus_product_id", table_name="product_skus")
    op.drop_table("product_skus")

    op.drop_index("ix_merchant_profiles_owner_user_id", table_name="merchant_profiles")
    op.drop_table("merchant_profiles")

    op.drop_index("ix_user_addresses_user_id", table_name="user_addresses")
    op.drop_table("user_addresses")

    op.drop_index("ix_user_roles_user_id", table_name="user_roles")
    op.drop_table("user_roles")

    op.drop_index("ix_users_phone", table_name="users")
    op.drop_index("ix_users_username", table_name="users")
    op.drop_table("users")
