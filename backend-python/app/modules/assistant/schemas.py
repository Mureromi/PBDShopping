from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class AssistantStreamRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=500)
    session_id: str | None = Field(default=None, max_length=128)
    search_mode: str = Field(default="auto")
    # Optional explicit UI filters merged with session context
    filters: dict[str, Any] | None = Field(default=None)


class AssistantSourceProduct(BaseModel):
    index: int  # 1-based ordinal corresponding to "第一款"/"第二款"
    product_id: int
    name: str
    category_name: str | None = None
    price: str
    available: int
    in_stock: bool
    images: list[str] = Field(default_factory=list)
    specs: dict[str, str] = Field(default_factory=dict)


class AssistantSourcePolicy(BaseModel):
    chunk_id: str
    title: str
    version: str
    scope: str
    content: str
    is_demo: bool = True


class AssistantComparisonRow(BaseModel):
    attribute: str
    values: list[str]


class AssistantSessionSummary(BaseModel):
    session_id: str
    message_count: int
    last_product_ids: list[int]
    filters: dict[str, Any]
    updated_at: str


class AssistantSessionDetail(BaseModel):
    session_id: str
    filters: dict[str, Any]
    last_product_ids: list[int]
    history: list[dict[str, Any]]
    updated_at: str
