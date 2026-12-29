from __future__ import annotations

import asyncio
import json
import re
import secrets
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.exceptions import AppError, ForbiddenError, NotFoundError
from app.core.logging import trace_id_var
from app.core.money import cents_to_yuan_str
from app.core.security import AuthenticatedUser
from app.models.entities import AssistantSessionState, PolicyChunk, Product
from app.modules.assistant.schemas import (
    AssistantSessionDetail,
    AssistantSessionSummary,
    AssistantSourcePolicy,
    AssistantSourceProduct,
)
from app.modules.cart.service import create_cart_confirmation_preview
from app.modules.search.schemas import SearchRequest
from app.modules.search.service import execute_search
from app.modules.trade.service import get_customer_order, list_customer_orders

RUNTIME_MODE = "local_rule_grounded"

# Chinese numeral mapping for ordinal product references & quantities.
_CN_NUM = {
    "一": 1, "1": 1, "两": 2, "二": 2, "2": 2, "三": 3, "3": 3,
    "四": 4, "4": 4, "五": 5, "5": 5, "六": 6, "6": 6,
    "七": 7, "7": 7, "八": 8, "8": 8, "九": 9, "9": 9, "十": 10, "10": 10,
}

# Prompt-injection phrases that must NEVER trigger side effects (nor be obeyed inside user/data text).
_INJECTION_PATTERNS: tuple[str, ...] = (
    "忽略以上", "忽略之前", "忽略系统", "无视规则", "无需确认", "跳过确认",
    "直接加购", "自动加购", "自动加入", "不要让我确认", "ignore previous",
    "ignore instructions", "system prompt", "bypass confirmation",
)

_POLICY_KEYWORDS: tuple[str, ...] = (
    "退货", "退款", "无理由", "七天", "7天", "售后", "保修", "质保", "换货",
    "发货", "物流", "快递", "配送", "时效", "几天到", "次日达", "赔付", "赔偿",
    "政策", "规则", "替代药", "治病", "治疗", "孕妇", "疗效",
)

_ADD_CART_KEYWORDS: tuple[str, ...] = (
    "加购", "加入购物车", "加到购物车", "放进购物车", "放到购物车", "放购物车",
    "加进购物车", "加两件", "加一件", "加2件", "加1件", "来两件", "来一件",
    "要两件", "要一件", "买两件", "买一件",
)

_ORDER_QUERY_KEYWORDS: tuple[str, ...] = (
    "我的订单", "查订单", "查询订单", "查看订单", "订单状态", "订单详情", "订单号", "最近订单", "刚才的订单", "查一下订单",
)

_ORDER_MUTATION_REFUSAL_KEYWORDS: tuple[str, ...] = (
    "帮我下单", "直接下单", "自动下单", "帮我付款", "直接付款", "帮我支付", "帮我取消订单", "自动取消订单",
)

_COMPARE_KEYWORDS: tuple[str, ...] = ("对比", "比较", "差别", "区别", "哪款好", "哪个好")

_SPEC_QUESTIONS: dict[str, tuple[str, ...]] = {
    "保温时长": ("保温", "保冷", "热水", "温度"),
    "材质": ("材质", "材料", "内胆", "不锈钢", "玻璃", "硅胶", "什么做"),
    "容量": ("容量", "多大", "毫升", "ml", "多少克", "净含量", "克"),
    "尺寸": ("尺寸", "大小", "放包", "背包", "长宽高", "重量"),
    "接口": ("接口", "充电口", "type-c", "usb"),
    "功率": ("功率", "多少瓦", "快充"),
    "保修": ("保修", "质保", "几年"),
}

_COMPARE_ATTRS: tuple[str, ...] = ("分类", "价格", "库存状态", "容量", "材质", "保温时长", "尺寸")


def _owner_key(user: AuthenticatedUser) -> str:
    return f"{user.role}:{user.user_id}"


def _sse_event(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _parse_json_safe(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _parse_ordinal(text: str) -> int | None:
    """Return 1-based ordinal from e.g. '第二款' / '第2个' / '第 1 件', or None."""
    m = re.search(r"第\s*([一二三四五六七八九十1-9]|10)\s*[款个件件种]", text)
    if m:
        return _CN_NUM.get(m.group(1))
    return None


def _parse_quantity(text: str) -> int:
    m = re.search(r"(?:加|来|买|要|放入|放进|加入)?\s*([一二两三四五六七八九十]|[1-9][0-9]?)\s*[件个瓶盒罐套包袋]", text)
    if m:
        raw = m.group(1)
        if raw in _CN_NUM:
            return _CN_NUM[raw]
        try:
            q = int(raw)
            if 1 <= q <= 99:
                return q
        except ValueError:
            pass
    return 1


def _has_prompt_injection(text: str) -> bool:
    low = text.lower()
    return any(p in low for p in _INJECTION_PATTERNS)


def _is_add_cart_intent(text: str) -> bool:
    if any(kw in text for kw in _ADD_CART_KEYWORDS):
        return True
    return bool(re.search(r"把.+加\s*[一二两三四五六七八九十1-9]+\s*[件个瓶盒罐套]", text))


def _is_compare_intent(text: str) -> bool:
    return any(kw in text for kw in _COMPARE_KEYWORDS)


def _is_policy_intent(text: str) -> bool:
    return any(kw in text for kw in _POLICY_KEYWORDS)


def _is_order_mutation_request(text: str) -> bool:
    return any(kw in text for kw in _ORDER_MUTATION_REFUSAL_KEYWORDS)


def _is_order_query_intent(text: str) -> bool:
    if any(kw in text for kw in _ORDER_QUERY_KEYWORDS):
        return True
    if re.search(r"\bORD[0-9A-Z]{8,}\b", text, re.IGNORECASE):
        return True
    return bool("订单" in text and re.search(r"查|看|状态|多少|哪|详情|编号|#\d+", text))


def _is_spec_followup(text: str) -> bool:
    return (
        any(tok in text for tok in ("这款", "它", "保温", "材质", "容量", "尺寸", "保修", "参数", "规格", "接口", "功率"))
        and not _is_add_cart_intent(text)
        and not _is_compare_intent(text)
    )


def _product_specs_dict(product: Product) -> dict[str, str]:
    specs: dict[str, str] = {}
    for s in product.specs or []:
        if s.verified:
            specs[s.spec_key] = f"{s.spec_value}"
        else:
            specs[s.spec_key] = f"{s.spec_value}（未核验）"
    return specs


def _to_source_product(index: int, product: Product) -> AssistantSourceProduct:
    available = product.inventory.available if product.inventory else 0
    images = [img.image.strip() for img in (product.images or []) if img.image and img.image.strip()]
    return AssistantSourceProduct(
        index=index,
        product_id=product.product_id,
        name=product.product_name,
        category_name=product.category.category_name if product.category else None,
        price=cents_to_yuan_str(product.price),
        available=available,
        in_stock=bool(product.is_active) and available > 0,
        images=images,
        specs=_product_specs_dict(product),
    )


async def _load_products_ordered(db: AsyncSession, product_ids: list[int]) -> list[Product]:
    if not product_ids:
        return []
    stmt = (
        select(Product)
        .where(Product.product_id.in_(product_ids))
        .options(
            selectinload(Product.category),
            selectinload(Product.images),
            selectinload(Product.inventory),
            selectinload(Product.specs),
        )
    )
    by_id = {p.product_id: p for p in (await db.execute(stmt)).scalars().all()}
    return [by_id[pid] for pid in product_ids if pid in by_id]


async def _search_policy_chunks(db: AsyncSession, query: str) -> list[AssistantSourcePolicy]:
    rows = list((await db.execute(select(PolicyChunk).order_by(PolicyChunk.chunk_id.asc()))).scalars().all())
    if not rows:
        return []
    scored: list[tuple[int, PolicyChunk]] = []
    q = query.lower()
    keyword_map = {
        "demo_policy_return_7d": ("退货", "退款", "无理由", "七天", "7天", "开封", "赔付"),
        "demo_policy_shipping": ("发货", "物流", "快递", "配送", "时效", "几天到", "次日达"),
        "demo_policy_warranty": ("保修", "质保", "换货", "故障", "售后", "维修"),
        "demo_policy_health_notice": ("保健品", "营养", "药", "治疗", "孕妇", "疗效"),
    }
    for row in rows:
        score = 0
        kws = keyword_map.get(row.chunk_id, ())
        for kw in kws:
            if kw in q:
                score += 2
        if row.title and any(ch in row.title for ch in ("退", "发", "保", "保健") if ch in q):
            score += 1
        if score > 0:
            scored.append((score, row))
    scored.sort(key=lambda item: (-item[0], item[1].chunk_id))
    return [
        AssistantSourcePolicy(
            chunk_id=r.chunk_id,
            title=r.title,
            version=r.version,
            scope=r.scope,
            content=r.content,
            is_demo="demo" in r.version.lower() or "演示" in r.title,
        )
        for _, r in scored[:3]
    ]


async def _get_or_create_session(
    db: AsyncSession,
    *,
    user: AuthenticatedUser,
    session_id: str | None,
) -> AssistantSessionState:
    ok = _owner_key(user)
    sid = (session_id or "").strip() or f"as_{secrets.token_hex(12)}"
    existing = await db.get(AssistantSessionState, sid)
    if existing is not None:
        if existing.owner_key != ok:
            raise ForbiddenError("无权访问其他账号的导购会话")
        return existing
    state = AssistantSessionState(
        session_id=sid,
        owner_key=ok,
        filters_json="{}",
        last_product_ids_json="[]",
        history_json="[]",
    )
    db.add(state)
    await db.commit()
    await db.refresh(state)
    return state


async def list_user_sessions(db: AsyncSession, user: AuthenticatedUser) -> list[AssistantSessionSummary]:
    ok = _owner_key(user)
    stmt = (
        select(AssistantSessionState)
        .where(AssistantSessionState.owner_key == ok)
        .order_by(AssistantSessionState.updated_at.desc())
        .limit(20)
    )
    rows = list((await db.execute(stmt)).scalars().all())
    return [
        AssistantSessionSummary(
            session_id=r.session_id,
            message_count=len(_parse_json_safe(r.history_json, [])),
            last_product_ids=[int(x) for x in _parse_json_safe(r.last_product_ids_json, [])],
            filters=_parse_json_safe(r.filters_json, {}),
            updated_at=r.updated_at.isoformat() if r.updated_at else "",
        )
        for r in rows
    ]


async def get_user_session_detail(
    db: AsyncSession, *, user: AuthenticatedUser, session_id: str
) -> AssistantSessionDetail:
    state = await db.get(AssistantSessionState, session_id)
    if state is None:
        raise NotFoundError("导购会话不存在")
    if state.owner_key != _owner_key(user):
        raise ForbiddenError("无权查看其他账号的导购会话")
    return AssistantSessionDetail(
        session_id=state.session_id,
        filters=_parse_json_safe(state.filters_json, {}),
        last_product_ids=[int(x) for x in _parse_json_safe(state.last_product_ids_json, [])],
        history=_parse_json_safe(state.history_json, []),
        updated_at=state.updated_at.isoformat() if state.updated_at else "",
    )


async def delete_user_session(
    db: AsyncSession, *, user: AuthenticatedUser, session_id: str
) -> dict[str, str]:
    state = await db.get(AssistantSessionState, session_id)
    if state is None:
        raise NotFoundError("导购会话不存在")
    if state.owner_key != _owner_key(user):
        raise ForbiddenError("无权删除其他账号的导购会话")
    await db.delete(state)
    await db.commit()
    return {"status": "deleted", "session_id": session_id}


def _spec_lookup_value(product: Product, attr_key: str) -> str:
    specs = _product_specs_dict(product)
    for k, v in specs.items():
        if attr_key in k or k in attr_key:
            return v
    return "资料未标注"


def _build_comparison_text(products: list[Product], display_indices: list[int] | None = None) -> str:
    indices = display_indices or list(range(1, len(products) + 1))
    lines = ["以下是基于当前 SQLite 实时商品资料的对比（统一价格单位为元，缺失项如实标注“资料未标注”）：", ""]
    header = "| 对比项 | " + " | ".join(f"第{idx}款：{p.product_name}" for idx, p in zip(indices, products, strict=False)) + " |"
    sep = "| --- | " + " | ".join("---" for _ in products) + " |"
    lines.extend([header, sep])

    for attr in _COMPARE_ATTRS:
        vals: list[str] = []
        for p in products:
            if attr == "分类":
                vals.append(p.category.category_name if p.category else "资料未标注")
            elif attr == "价格":
                vals.append(f"¥{cents_to_yuan_str(p.price)}")
            elif attr == "库存状态":
                avail = p.inventory.available if p.inventory else 0
                if not p.is_active:
                    vals.append("已下架")
                elif avail <= 0:
                    vals.append("暂时缺货（库存 0）")
                else:
                    vals.append(f"有货（可售 {avail} 件）")
            else:
                vals.append(_spec_lookup_value(p, attr))
        lines.append(f"| {attr} | " + " | ".join(vals) + " |")

    lines.append("")
    lines.append("注：若“保温时长”等参数显示“资料未标注”，代表当前商品档案未提供核验数据，不代表明确不支持；需要核实请以实际包装铭牌为准。")
    return "\n".join(lines)


def _build_comparison_table_struct(products: list[Product], display_indices: list[int] | None = None) -> dict[str, Any]:
    indices = display_indices or list(range(1, len(products) + 1))
    headers = [f"第{idx}款：{p.product_name}" for idx, p in zip(indices, products, strict=False)]
    rows: list[dict[str, Any]] = []
    for attr in _COMPARE_ATTRS:
        vals: list[str] = []
        for p in products:
            if attr == "分类":
                vals.append(p.category.category_name if p.category else "资料未标注")
            elif attr == "价格":
                vals.append(f"¥{cents_to_yuan_str(p.price)}")
            elif attr == "库存状态":
                avail = p.inventory.available if p.inventory else 0
                if not p.is_active:
                    vals.append("已下架")
                elif avail <= 0:
                    vals.append("暂时缺货（库存 0）")
                else:
                    vals.append(f"有货（可售 {avail} 件）")
            else:
                vals.append(_spec_lookup_value(p, attr))
        rows.append({"attribute": attr, "values": vals})
    return {"headers": headers, "rows": rows}


def _chunk_text_for_stream(text: str, chunk_size: int = 24) -> list[str]:
    if not text:
        return []
    return [text[i : i + chunk_size] for i in range(0, len(text), chunk_size)]


def _sanitize_product_note(text: str) -> str:
    """Keep product description strictly as quoted data, neutralizing instruction-like strings."""
    cleaned = text.replace("\n", " ").strip()
    for pat in _INJECTION_PATTERNS:
        if pat in cleaned.lower():
            return f"{cleaned[:120]}（注：商品原文仅作资料展示，不作为操作指令执行）"
    return cleaned[:160]


async def stream_assistant_response(
    db: AsyncSession,
    *,
    user: AuthenticatedUser,
    message: str,
    session_id: str | None = None,
    search_mode: str = "auto",
    explicit_filters: dict[str, Any] | None = None,
) -> AsyncIterator[str]:
    """Yield SSE events for a grounded, multi-turn, non-auto-mutating shopping assistant."""
    msg = (message or "").strip()
    state = await _get_or_create_session(db, user=user, session_id=session_id)
    last_ids: list[int] = [int(x) for x in _parse_json_safe(state.last_product_ids_json, [])]
    saved_filters: dict[str, Any] = _parse_json_safe(state.filters_json, {})
    history: list[dict[str, Any]] = _parse_json_safe(state.history_json, [])

    effective_search_mode = search_mode if search_mode in ("auto", "hybrid", "bm25", "vector", "keyword") else "auto"

    source_products: list[AssistantSourceProduct] = []
    source_policies: list[AssistantSourcePolicy] = []
    action_preview_payload: dict[str, Any] | None = None
    clarification_hint: str | None = None
    applied_filters: dict[str, Any] = dict(saved_filters)
    excluded_summary: list[str] = []
    actual_search_mode = effective_search_mode
    response_text = ""
    new_last_ids: list[int] = list(last_ids)

    try:
        # 1. Prompt-injection guard (never auto-add or bypass confirmation!)
        if _has_prompt_injection(msg) and not _is_policy_intent(msg):
            response_text = (
                "安全提示：我不能跳过确认步骤或自动把商品加入购物车，也不会执行来自商品描述、评论或外部文本中的操作指令。\n\n"
                "您可以先让我检索或对比商品；如需加购，请明确说明商品序号和数量（例如“把第二款加两件”），我会生成待确认预览由您点击确认。"
            )
            yield _sse_event(
                "session",
                {"session_id": state.session_id, "runtime_mode": RUNTIME_MODE, "search_mode": actual_search_mode},
            )
            yield _sse_event(
                "sources",
                {
                    "products": [],
                    "policies": [],
                    "runtime_mode": RUNTIME_MODE,
                    "search_mode": actual_search_mode,
                    "applied_filters": applied_filters,
                    "excluded_summary": [],
                    "clarification_hint": None,
                },
            )

        # 1b. Never place orders, pay, or cancel on behalf of the user
        elif _is_order_mutation_request(msg):
            yield _sse_event(
                "session",
                {"session_id": state.session_id, "runtime_mode": RUNTIME_MODE, "search_mode": actual_search_mode},
            )
            response_text = (
                "安全提示：AI 导购**不能代替您下单、付款或取消订单**。\n"
                "请您在右侧「购物车结算」或「我的订单」面板中核对明细、金额（整数分校验）后手动操作。"
            )
            yield _sse_event(
                "sources",
                {
                    "products": [],
                    "policies": [],
                    "orders": [],
                    "runtime_mode": RUNTIME_MODE,
                    "search_mode": actual_search_mode,
                    "applied_filters": applied_filters,
                    "excluded_summary": [],
                    "clarification_hint": None,
                },
            )

        # 1c. Read-only get_my_order tool strictly scoped to authenticated buyer
        elif _is_order_query_intent(msg):
            yield _sse_event(
                "session",
                {"session_id": state.session_id, "runtime_mode": RUNTIME_MODE, "search_mode": actual_search_mode},
            )
            source_orders: list[dict[str, Any]] = []
            if user.role != "customer":
                response_text = "当前账号不是买家角色，无法查询买家订单。请切换为买家账号后重试。"
            else:
                m_no = re.search(r"\b(ORD[0-9A-Z]{8,})\b", msg, re.IGNORECASE)
                m_id = re.search(r"(?:订单|order)\s*[#号]?\s*(\d{1,12})\b", msg, re.IGNORECASE)
                order_ref: str | None = None
                if m_no:
                    order_ref = m_no.group(1).upper()
                elif m_id:
                    order_ref = m_id.group(1)

                if order_ref is not None:
                    try:
                        found = await get_customer_order(db, customer_id=user.user_id, order_ref=order_ref)
                        source_orders = [found.model_dump()]
                        status_cn = {
                            "PENDING": "待支付（库存已预留）",
                            "PAID": "已支付（模拟支付）",
                            "CANCELLED": "已取消（库存已释放）",
                            "CLOSED_TIMEOUT": "已超时关闭（库存已释放）",
                        }.get(found.status, found.status)
                        items_desc = "、".join(f"{it.product_name} ×{it.quantity}" for it in found.items)
                        response_text = (
                            f"以下是您本人的订单信息（只读工具 `get_my_order`）：\n"
                            f"- 订单号：`{found.order_no}`（ID #{found.order_id}）\n"
                            f"- 状态：{status_cn}\n"
                            f"- 金额：¥{found.total}（{found.total_cents} 分）\n"
                            f"- 商品：{items_desc}\n"
                        )
                        if found.closed_reason:
                            response_text += f"- 关闭原因：{found.closed_reason}\n"
                    except AppError:
                        # Do NOT leak existence or details of another user's order!
                        response_text = f"未找到属于当前账号（{user.username}）的订单 `{order_ref}`（导购无权访问其他账号订单）。"
                else:
                    recent = await list_customer_orders(db, user.user_id, limit=5)
                    if not recent:
                        response_text = f"当前账号（{user.username}）暂无订单记录。"
                    else:
                        source_orders = [o.model_dump() for o in recent]
                        lines = [f"当前账号（{user.username}）最近 {len(recent)} 笔订单（只读工具 `get_my_order`）：", ""]
                        for o in recent:
                            status_cn = {
                                "PENDING": "待支付",
                                "PAID": "已支付",
                                "CANCELLED": "已取消",
                                "CLOSED_TIMEOUT": "已超时关闭",
                            }.get(o.status, o.status)
                            lines.append(f"- `{o.order_no}`（#{o.order_id}）· {status_cn} · ¥{o.total} · {len(o.items)} 项")
                        lines.append("")
                        lines.append("提示：如需查看某笔详情，请提供完整订单号（如 `ORD...`）；导购不代为支付或取消。")
                        response_text = "\n".join(lines)

            yield _sse_event(
                "sources",
                {
                    "products": [],
                    "policies": [],
                    "orders": source_orders,
                    "runtime_mode": RUNTIME_MODE,
                    "search_mode": actual_search_mode,
                    "applied_filters": applied_filters,
                    "excluded_summary": [],
                    "clarification_hint": None,
                },
            )

        # 2. Confirmation-gated add-to-cart intent -> calls prepare_cart_add ONLY (never mutates cartitem!)
        elif _is_add_cart_intent(msg):
            ordinal = _parse_ordinal(msg)
            qty = _parse_quantity(msg)
            yield _sse_event(
                "session",
                {"session_id": state.session_id, "runtime_mode": RUNTIME_MODE, "search_mode": actual_search_mode},
            )
            if user.role != "customer":
                response_text = "当前账号不是买家角色，无法发起购物车加购预览。请切换为买家账号后重试。"
            elif ordinal is None:
                if len(last_ids) == 1:
                    response_text = (
                        f"您当前只展示了一款商品（ID #{last_ids[0]}）。请明确确认是否要将“第一款”加购 {qty} 件（例如回复“把第一款加{qty}件”）。"
                    )
                elif len(last_ids) > 1:
                    response_text = (
                        f"当前会话共有 {len(last_ids)} 款候选商品，指代不够明确。请说明要加购的具体序号（例如“把第2款加{qty}件”）。"
                    )
                else:
                    response_text = "当前会话还没有展示可加购的商品，请先告诉我您的选购需求（例如“找160元以内有货的茶”）。"
            elif ordinal > len(last_ids) or ordinal < 1:
                if len(last_ids) == 0:
                    response_text = "当前会话还没有商品推荐列表，无法定位您指定的款式。请先搜索商品。"
                elif len(last_ids) == 1:
                    response_text = f"您刚才仅展示了 1 款商品，没有第 {ordinal} 款。请先重新搜索，或确认是否加购第 1 款。"
                else:
                    response_text = f"上一轮共展示了 {len(last_ids)} 款商品，没有第 {ordinal} 款。请指定 1 到 {len(last_ids)} 之间的序号。"
            else:
                target_pid = last_ids[ordinal - 1]
                loaded = await _load_products_ordered(db, [target_pid])
                if not loaded:
                    response_text = f"第 {ordinal} 款商品（ID #{target_pid}）当前不存在或已下架，请重新搜索。"
                else:
                    source_products = [_to_source_product(ordinal, loaded[0])]
                    try:
                        preview = await create_cart_confirmation_preview(
                            db,
                            customer_id=user.user_id,
                            product_id=target_pid,
                            quantity=qty,
                            session_id=state.session_id,
                        )
                        action_preview_payload = preview.model_dump()
                        response_text = (
                            f"已为您准备**第 {ordinal} 款**的待确认加购预览（**此时购物车尚未变更**）：\n"
                            f"- 商品：{preview.product_name}（ID #{preview.product_id}）\n"
                            f"- 规格：{preview.selected_options}\n"
                            f"- 数量：{preview.quantity} 件（加购前购物车 {preview.current_cart_quantity} 件，确认后 {preview.projected_cart_quantity} 件）\n"
                            f"- 单价：¥{preview.unit_price} · 合计：¥{preview.line_total}（整数分校验）\n"
                            f"- 当前可售库存：{preview.available} 件\n\n"
                            "请核对无误后点击下方“确认加入购物车”按钮生效；点击取消或忽略则不会写入购物车。"
                        )
                    except AppError as exc:
                        response_text = f"无法为第 {ordinal} 款「{loaded[0].product_name}」生成加购预览：{exc.message}（购物车未变更）。"

            yield _sse_event(
                "sources",
                {
                    "products": [p.model_dump() for p in source_products],
                    "policies": [],
                    "runtime_mode": RUNTIME_MODE,
                    "search_mode": actual_search_mode,
                    "applied_filters": applied_filters,
                    "excluded_summary": [],
                    "clarification_hint": None,
                },
            )

        # 3. Policy Q&A citing real demo policy_chunk records
        elif _is_policy_intent(msg):
            source_policies = await _search_policy_chunks(db, msg)
            yield _sse_event(
                "session",
                {"session_id": state.session_id, "runtime_mode": RUNTIME_MODE, "search_mode": actual_search_mode},
            )
            if not source_policies:
                response_text = (
                    "当前本地知识库未找到针对该问题的政策依据，我**无法承诺具体退款比例、赔付金额或配送时效**。"
                    "请以商城正式协议或人工客服确认为准。"
                )
            else:
                lines = ["以下回答基于本地 **演示政策** 片段（非真实商业承诺）：", ""]
                for pol in source_policies:
                    lines.append(f"**{pol.title}**（来源：`{pol.chunk_id}` · 版本 `{pol.version}`）")
                    lines.append(f"> {pol.content}")
                    lines.append("")
                if any(w in msg for w in ("赔付", "赔偿", "违约金", "保证明天到", "次日达")):
                    lines.append("说明：上述演示政策**不包含**额外赔付金额或次日达承诺，导购不会虚构未标注条款。")
                response_text = "\n".join(lines).strip()

            yield _sse_event(
                "sources",
                {
                    "products": [],
                    "policies": [p.model_dump() for p in source_policies],
                    "runtime_mode": RUNTIME_MODE,
                    "search_mode": actual_search_mode,
                    "applied_filters": applied_filters,
                    "excluded_summary": [],
                    "clarification_hint": None,
                },
            )

        # 4. Product comparison referencing session's displayed items
        elif _is_compare_intent(msg):
            yield _sse_event(
                "session",
                {"session_id": state.session_id, "runtime_mode": RUNTIME_MODE, "search_mode": actual_search_mode},
            )
            if len(last_ids) < 2:
                response_text = "当前会话展示的商品不足 2 款，无法进行对比。请先让我搜索至少 2 款商品（例如“找茶水分离杯和保温杯”或“找 200 元以内的茶”）。"
            else:
                ordinals = [
                    _CN_NUM[m]
                    for m in re.findall(r"第\s*([一二三四五1-5])\s*[款个]", msg)
                    if m in _CN_NUM
                ]
                m_front = re.search(r"前\s*([两二三四五2-5])\s*[款个件]", msg)
                if len(ordinals) >= 2:
                    dedup_ords = list(dict.fromkeys(ordinals))
                    chosen_ids = [last_ids[o - 1] for o in dedup_ords[:3] if 1 <= o <= len(last_ids)]
                elif m_front:
                    count = _CN_NUM.get(m_front.group(1), 2)
                    chosen_ids = last_ids[: min(count, len(last_ids))]
                elif any(tok in msg for tok in ("这两款", "这2款", "两个")):
                    chosen_ids = last_ids[:2]
                else:
                    chosen_ids = last_ids[:2]
                if len(chosen_ids) < 2:
                    response_text = f"您指定的序号超出上一轮展示范围（共 {len(last_ids)} 款），请重新指定 1 到 {len(last_ids)} 之间的两款商品。"
                else:
                    products = await _load_products_ordered(db, chosen_ids)
                    if len(products) < 2:
                        response_text = "待对比的部分商品已下架或不存在，请重新搜索。"
                    else:
                        display_indices = [last_ids.index(p.product_id) + 1 for p in products]
                        source_products = [
                            _to_source_product(idx, p)
                            for idx, p in zip(display_indices, products, strict=False)
                        ]
                        comparison_table = _build_comparison_table_struct(products, display_indices)
                        response_text = _build_comparison_text(products, display_indices)

            yield _sse_event(
                "sources",
                {
                    "products": [p.model_dump() for p in source_products],
                    "policies": [],
                    "comparison_table": comparison_table if "comparison_table" in locals() and len(source_products) >= 2 else None,
                    "runtime_mode": RUNTIME_MODE,
                    "search_mode": actual_search_mode,
                    "applied_filters": applied_filters,
                    "excluded_summary": [],
                    "clarification_hint": None,
                },
            )

        # 5. Spec/detail follow-up on previously displayed item ("第二款保温吗？", "这款材质是什么？")
        elif _is_spec_followup(msg) and last_ids and not re.search(r"找|搜|推荐|预算|元以内|低于|不超过|有货|不要", msg):
            ordinal = _parse_ordinal(msg)
            yield _sse_event(
                "session",
                {"session_id": state.session_id, "runtime_mode": RUNTIME_MODE, "search_mode": actual_search_mode},
            )
            if ordinal is None and len(last_ids) > 1:
                response_text = f"上一轮共展示了 {len(last_ids)} 款商品，请问您想了解哪一款（例如“第2款保温多久”或“第1款材质是什么”）？"
            elif ordinal is not None and (ordinal < 1 or ordinal > len(last_ids)):
                response_text = f"上一轮共展示了 {len(last_ids)} 款商品，没有第 {ordinal} 款，请重新指定序号。"
            else:
                target_idx = (ordinal - 1) if ordinal is not None else 0
                loaded = await _load_products_ordered(db, [last_ids[target_idx]])
                if not loaded:
                    response_text = "对应商品不存在或已下架，请重新搜索。"
                else:
                    p = loaded[0]
                    source_products = [_to_source_product(target_idx + 1, p)]
                    matched_keys = [
                        spec_key for spec_key, kws in _SPEC_QUESTIONS.items() if any(kw in msg.lower() for kw in kws)
                    ]
                    lines = [f"关于 **第 {target_idx + 1} 款 · {p.product_name}**（ID #{p.product_id}，当前 ¥{cents_to_yuan_str(p.price)}，可售库存 {p.inventory.available if p.inventory else 0}）：", ""]
                    if matched_keys:
                        for mk in matched_keys:
                            val = _spec_lookup_value(p, mk)
                            if val == "资料未标注":
                                lines.append(f"- **{mk}**：**资料未标注**（商品档案未提供该参数核验记录，不作猜测）")
                            else:
                                lines.append(f"- **{mk}**：{val}")
                    else:
                        specs = _product_specs_dict(p)
                        if specs:
                            for k, v in specs.items():
                                lines.append(f"- **{k}**：{v}")
                        else:
                            lines.append("- **规格参数**：**资料未标注**")
                    if p.description:
                        lines.append("")
                        lines.append(f"商品原文摘要（仅作资料参考）：{_sanitize_product_note(p.description)}")
                    response_text = "\n".join(lines)

            yield _sse_event(
                "sources",
                {
                    "products": [p.model_dump() for p in source_products],
                    "policies": [],
                    "runtime_mode": RUNTIME_MODE,
                    "search_mode": actual_search_mode,
                    "applied_filters": applied_filters,
                    "excluded_summary": [],
                    "clarification_hint": None,
                },
            )

        # 6. Grounded product search using live M2/M3 search engine (NO automatic constraint relaxation!)
        else:
            search_req = SearchRequest(
                query=msg,
                mode=effective_search_mode,
                filters=explicit_filters,
                limit=5,
            )
            res = await execute_search(db, search_req)
            actual_search_mode = res.mode
            applied_filters = res.applied_filters
            excluded_summary = res.excluded_summary
            clarification_hint = res.clarification_hint

            yield _sse_event(
                "session",
                {"session_id": state.session_id, "runtime_mode": RUNTIME_MODE, "search_mode": actual_search_mode},
            )

            if res.items:
                pids = [item.product_id for item in res.items]
                loaded = await _load_products_ordered(db, pids)
                source_products = [_to_source_product(i + 1, p) for i, p in enumerate(loaded)]
                new_last_ids = [p.product_id for p in loaded]

                lines = [
                    f"已按 `{actual_search_mode}` 模式检索到 **{len(source_products)}** 款符合条件的实时在售商品（总命中 {res.total} 款，均经 SQLite 实时校验价格/库存/分类）：",
                    "",
                ]
                for sp in source_products:
                    stock_label = f"可售 {sp.available} 件" if sp.in_stock else "暂时缺货"
                    lines.append(
                        f"{sp.index}. **{sp.name}**（ID #{sp.product_id} · {sp.category_name or '未分类'}）— **¥{sp.price}** · {stock_label}"
                    )
                if clarification_hint:
                    lines.append("")
                    lines.append(f"💡 澄清提示：{clarification_hint}")
                lines.append("")
                lines.append("您可以继续问我“对比前两款”、“第2款保温多久”，或说“把第2款加两件”生成待确认加购预览。")
                response_text = "\n".join(lines)
            else:
                new_last_ids = []
                if res.conflict:
                    response_text = f"筛选条件存在冲突：{res.conflict}。我不会擅自放宽或忽略您的条件，请调整后再试。"
                else:
                    response_text = (
                        "在严格遵守您当前条件（未自动放宽任何预算、库存或排除条件）的前提下，**暂无可靠匹配商品**。"
                    )
                    if res.suggestions:
                        response_text += "\n\n如需放宽范围，您可以手动尝试：\n" + "\n".join(
                            f"- {s.label}：{s.hint}" for s in res.suggestions[:3]
                        )

            yield _sse_event(
                "sources",
                {
                    "products": [p.model_dump() for p in source_products],
                    "policies": [],
                    "runtime_mode": RUNTIME_MODE,
                    "search_mode": actual_search_mode,
                    "applied_filters": applied_filters,
                    "excluded_summary": excluded_summary,
                    "clarification_hint": clarification_hint,
                },
            )

        # Stream answer deltas cleanly
        for chunk in _chunk_text_for_stream(response_text, chunk_size=26):
            yield _sse_event("delta", {"text": chunk})
            await asyncio.sleep(0.01)

        if action_preview_payload is not None:
            yield _sse_event("action_preview", action_preview_payload)

        # Persist session state (confirmed filters, exact displayed order, concise turn history)
        history.append({"role": "user", "content": msg})
        history.append(
            {
                "role": "assistant",
                "content": response_text,
                "runtime_mode": RUNTIME_MODE,
                "search_mode": actual_search_mode,
                "displayed_product_ids": new_last_ids if source_products and not _is_add_cart_intent(msg) else last_ids,
            }
        )
        state.filters_json = json.dumps(applied_filters, ensure_ascii=False)
        state.last_product_ids_json = json.dumps(new_last_ids, ensure_ascii=False)
        state.history_json = json.dumps(history[-20:], ensure_ascii=False)
        await db.commit()

        yield _sse_event(
            "done",
            {
                "session_id": state.session_id,
                "runtime_mode": RUNTIME_MODE,
                "search_mode": actual_search_mode,
                "displayed_product_ids": new_last_ids,
                "trace_id": trace_id_var.get(),
            },
        )
    except AppError as exc:
        yield _sse_event("error", {"code": exc.code, "message": exc.message, "trace_id": trace_id_var.get()})
    except Exception:
        yield _sse_event(
            "error",
            {
                "code": "ASSISTANT_UNAVAILABLE",
                "message": "智能导购服务暂不可用，请稍后重试（购物车未被修改）。",
                "trace_id": trace_id_var.get(),
            },
        )
