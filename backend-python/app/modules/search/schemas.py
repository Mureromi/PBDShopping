from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class SearchFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_price: str | None = Field(default=None, description="预算上限（元，两位小数字符串）")
    max_price_inclusive: bool = Field(default=True, description="上限是否包含边界（<= vs <）")
    min_price: str | None = Field(default=None, description="预算下限（元，两位小数字符串）")
    min_price_inclusive: bool = Field(default=True, description="下限是否包含边界（>= vs >）")
    exclude_categories: list[str] | None = Field(default=None, description="排除的分类名称列表")
    category_ids: list[int] | None = Field(default=None, description="限定分类 ID 列表")
    in_stock_only: bool | None = Field(default=None, description="仅看有货（available > 0）")


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(default="", max_length=200)
    filters: dict[str, Any] | None = Field(default=None)
    limit: int = Field(default=20, ge=1, le=50)
    mode: Literal["auto", "hybrid", "bm25", "vector", "keyword"] = Field(
        default="auto",
        description="auto=默认混合检索(不可用时自动降级)；可显式指定 hybrid/bm25/vector/keyword 供对照评测",
    )


class SearchEvidence(BaseModel):
    field: str  # name | description | category | spec | semantic
    text: str


class ChannelRanks(BaseModel):
    bm25_rank: int | None = None
    bm25_score: float | None = None
    vector_rank: int | None = None
    vector_score: float | None = None
    rrf_score: float | None = None


class SearchItem(BaseModel):
    product_id: int
    name: str
    category_id: int
    category_name: str | None = None
    description: str
    price: str  # Exact 2-decimal CNY string
    available: int
    in_stock: bool
    images: list[str] = Field(default_factory=list)
    evidence: list[SearchEvidence] = Field(default_factory=list)
    channels: ChannelRanks | None = None


class RelaxationSuggestion(BaseModel):
    action: str  # relax_price | allow_out_of_stock | remove_excluded_categories | clear_category_scope
    label: str
    hint: str


class SearchResponse(BaseModel):
    # Preserved M1 response contract fields
    items: list[SearchItem]
    total: int
    query: str
    applied_filters: dict[str, Any] = Field(default_factory=dict)
    mode: str  # hybrid | bm25_fallback | db_fallback | bm25 | vector | keyword
    trace_id: str

    # M2 additions (all optional/additive for backwards compatibility)
    parsed_text_query: str = ""
    search_scope: str = "global"  # global | category
    excluded_summary: list[str] = Field(default_factory=list)
    conflict: str | None = None
    suggestions: list[RelaxationSuggestion] = Field(default_factory=list)
    degradation_reason: str | None = None
    rrf_k: int | None = None
    embedding_info: dict[str, Any] | None = None
    clarification_hint: str | None = None
