"""通用接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None
    # S11 风险领用/接办的可选交接上下文：普通状态动作不使用这些字段。
    risk_id: int | str | None = None
    record_id: int | str | None = None
    credential_id: str | None = None
    evidence_id: str | None = None
    clause_id: int | str | None = None
    contract: str | None = None
    operator: str | None = None
    source: str | None = None
    filters: dict[str, Any] | None = None
    resume: bool | None = None
    credential: dict[str, Any] | None = None
