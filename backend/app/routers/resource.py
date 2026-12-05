"""统一资源接口：查询、导出、登记和动作按模块 key 分派到领域服务。"""
from __future__ import annotations

import csv
import io
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.schemas import ActionPayload, ActionResult, EntryPayload, PageResult
from app.services import service_for
from app.services.matching import csv_safe_cell
from app.services.risk_result import HANDOVER_ACTIONS

router = APIRouter(prefix="/api", tags=["业务资源"])


def require_service(module: str):
    service = service_for(module)
    if service is None:
        raise HTTPException(status_code=404, detail=f"未知业务模块：{module}")
    return service


def _query_filters(service, request: Request) -> dict[str, str]:
    """从查询串抽取本模块 LIST_FIELDS 内的非空筛选（旧版口径入口）。"""
    return {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in service.LIST_FIELDS and value.strip()
    }


@router.get("/{module}", response_model=PageResult[dict])
def list_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=20, ge=1, le=200),
) -> PageResult[dict]:
    service = require_service(module)
    filters = _query_filters(service, request)
    items, total = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=page, size=size)
    return PageResult(items=items, total=total, page=page, size=size)


@router.get("/{module}/export")
def export_entries(
    module: str,
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> StreamingResponse:
    service = require_service(module)
    filters = _query_filters(service, request)
    # CSV 继续按旧版范围处理：全量上限、原顺序、旧转义；匹配判断与列表共用。
    items, _ = service.list_entries(
        filters=filters, keyword=keyword, status=status, page=1, size=1_000_000)
    output = io.StringIO()
    output.write("﻿")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(["id", *service.LIST_FIELDS, "status"])
    for item in items:
        values = [item.get("id"), *(item.get(field, "") for field in service.LIST_FIELDS),
                  item.get("status", "")]
        writer.writerow([csv_safe_cell(value) for value in values])
    return StreamingResponse(
        iter([output.getvalue()]), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{module}.csv"'},
    )


@router.get("/{module}/{entry_id}", response_model=dict)
def get_entry(module: str, entry_id: int) -> dict[str, Any]:
    service = require_service(module)
    entry = service.get_entry(entry_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{service.ENTITY} {entry_id} 不存在或已归档")
    return entry


@router.post("/{module}", response_model=ActionResult)
def create_entry(module: str, payload: EntryPayload) -> ActionResult:
    service = require_service(module)
    entry, missing = service.create_entry(payload.values)
    if missing:
        return ActionResult(ok=False, message=f"缺少必填字段：{'、'.join(missing)}")
    return ActionResult(ok=True, message=f"{service.ENTITY}已登记", entry=entry)


def _handover_payload(payload: ActionPayload, entry_id: int) -> dict[str, Any]:
    """把通用动作载荷翻译成交接服务使用的平铺上下文。"""
    data: dict[str, Any] = {
        "action": payload.action,
        "operator": payload.operator,
        "source": payload.source or "generic-action",
        "credential_id": payload.credential_id,
        "evidence_id": payload.evidence_id,
        "contract": payload.contract,
        "filters": payload.filters,
        "resume": payload.resume,
        "credential": payload.credential,
    }
    if payload.risk_id is not None:
        data["risk_id"] = payload.risk_id
    elif payload.record_id is not None:
        data["risk_id"] = payload.record_id
    if payload.clause_id is not None:
        data["clause_id"] = payload.clause_id
    if payload.remark:
        data["remark"] = payload.remark
    # 通用动作路径下，路径上的 entry_id 就是被操作记录的身份。
    data.setdefault("path_entry_id", entry_id)
    return {key: value for key, value in data.items() if value is not None}


@router.post("/{module}/{entry_id}/actions", response_model=ActionResult)
def run_action(module: str, entry_id: int, payload: ActionPayload) -> ActionResult:
    service = require_service(module)
    action = payload.action.strip()

    # S11 风险领用/接办：复用统一动作入口，但分派到共用匹配+身份交接流程。
    if action in HANDOVER_ACTIONS:
        data = _handover_payload(payload, entry_id)
        if module == "risk_result":
            data.setdefault("risk_id", entry_id)
            outcome = service.claim_selected(data)
        elif module == "clause":
            data.setdefault("clause_id", entry_id)
            outcome = service.handover_risk(entry_id, data)
        else:
            outcome = {"ok": False, "code": "HANDOVER_UNSUPPORTED",
                       "message": f"动作「{action}」不适用于{module}模块的交接"}
        # 富结论（code/凭据/候选/接续目标）放在 entry 中，保持 ActionResult 契约。
        return ActionResult(
            ok=bool(outcome.get("ok")),
            message=str(outcome.get("message", "")),
            entry=outcome,
        )

    entry, message = service.run_action(entry_id, action)
    return ActionResult(ok=entry is not None, message=message, entry=entry)
