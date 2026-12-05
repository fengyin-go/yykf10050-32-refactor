"""风险评估查阅与证据交接路由（S11）。

提供风险筛选对照件、领取凭据、按身份领用/接办、失效后接续和归属查询。
所有判断都来自 ``RiskResultService`` + ``app.services.matching``，
与通用列表/CSV 接口共用同一套匹配解释。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

from app.services import service_for
from app.services.risk_result import RiskResultService

router = APIRouter(prefix="/api", tags=["风险评估交接"])


class HandoverBody(BaseModel):
    """交接请求的宽松载荷：字段全部可选，由服务按凭据/上下文解析。"""

    action: str | None = None
    risk_id: int | str | None = None
    record_id: int | str | None = None
    selected_id: int | str | None = None
    id: int | str | None = None
    credential_id: str | None = None
    token: str | None = None
    evidence_id: str | None = None
    clause_id: int | str | None = None
    contract: str | None = None
    clause_code: str | None = None
    operator: str | None = None
    handler: str | None = None
    source: str | None = None
    filters: dict[str, Any] | None = None
    keyword: str | None = None
    status: str | None = None
    selected: int | str | None = None
    resume: bool | None = None
    credential: dict[str, Any] | None = None
    payload: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        data = self.model_dump(exclude_none=True)
        # 兼容 {"payload": {...}} 嵌套写法。
        nested = data.pop("payload", None)
        if isinstance(nested, dict):
            merged = dict(nested)
            merged.update({k: v for k, v in data.items() if k not in merged})
            return merged
        return data


def _service() -> RiskResultService:
    svc = service_for("risk_result")
    assert isinstance(svc, RiskResultService)
    return svc


# ---------------------------------------------------------------------------
# 风险筛选对照件：说明 CSV 使用的输入与实际取得的评估
# ---------------------------------------------------------------------------
def filter_evidence(
    request: Request,
    keyword: str | None = Query(default=None),
    status: str | None = Query(default=None),
    selected_id: int | str | None = Query(default=None),
    source: str = Query(default="query"),
) -> dict[str, Any]:
    svc = _service()
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in svc.LIST_FIELDS and value.strip()
    }
    return svc.build_evidence(
        filters=filters, keyword=keyword, status=status,
        selected_id=selected_id or request.query_params.get("selected"),
        source=source,
    )


# 写法统一：常见命名别名与中文路径都指向同一对照件判断；
# 显式 operation_id 避免连字符/下划线路径被规范化后产生重复 ID。
_EVIDENCE_ALIASES = (
    ("/risk_result/filter-evidence", "risk_filter_evidence_main"),
    ("/risk_result/filter_evidence", "risk_filter_evidence_snake"),
    ("/risk_result/evidence", "risk_filter_evidence_alias"),
    ("/risk_result/filter-comparison", "risk_filter_comparison_alias"),
    ("/risk_result/筛选对照件", "risk_filter_evidence_cn"),
)
for _path, _operation_id in _EVIDENCE_ALIASES:
    router.add_api_route(
        _path,
        filter_evidence,
        methods=["GET"],
        tags=["风险评估交接"],
        name=_operation_id,
        operation_id=_operation_id,
    )


# ---------------------------------------------------------------------------
# 领取凭据签发
# ---------------------------------------------------------------------------
@router.post("/risk_result/credentials")
def issue_credential(body: HandoverBody) -> dict[str, Any]:
    return _service().issue_credential(body.to_dict())


@router.post("/risk_result/credential")
def issue_credential_alias(body: HandoverBody) -> dict[str, Any]:
    return _service().issue_credential(body.to_dict())


# ---------------------------------------------------------------------------
# 领用选中风险（凭据只能指向原选中记录 id）
# ---------------------------------------------------------------------------
@router.post("/risk_result/claims")
def claim(body: HandoverBody) -> dict[str, Any]:
    return _service().claim_selected(body.to_dict())


@router.post("/risk_result/claim")
def claim_alias(body: HandoverBody) -> dict[str, Any]:
    return _service().claim_selected(body.to_dict())


@router.post("/risk_result/领用")
def claim_cn(body: HandoverBody) -> dict[str, Any]:
    return _service().claim_selected(body.to_dict())


# ---------------------------------------------------------------------------
# 选择失效后的接续办理
# ---------------------------------------------------------------------------
@router.post("/risk_result/continue")
def continue_selection(body: HandoverBody) -> dict[str, Any]:
    return _service().continue_selection(body.to_dict())


@router.post("/risk_result/resume")
def resume_alias(body: HandoverBody) -> dict[str, Any]:
    return _service().continue_selection(body.to_dict())


@router.post("/risk_result/continue-selection")
def continue_selection_alias(body: HandoverBody) -> dict[str, Any]:
    return _service().continue_selection(body.to_dict())


@router.post("/risk_result/接续")
def continue_cn(body: HandoverBody) -> dict[str, Any]:
    return _service().continue_selection(body.to_dict())


# ---------------------------------------------------------------------------
# 交接完成与归属查询（持续可查）
# ---------------------------------------------------------------------------
@router.post("/risk_result/handover/{handover_id}/complete")
def complete_handover(handover_id: int | str, body: HandoverBody | None = None) -> dict[str, Any]:
    return _service().complete_handover(handover_id, (body or HandoverBody()).to_dict())


@router.get("/risk_result/handover")
def handover_list(
    risk_id: int | str | None = Query(default=None),
    clause_id: int | str | None = Query(default=None),
    operator: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    return _service().handover_records(
        risk_id=risk_id, clause_id=clause_id, operator=operator, status=status)


@router.get("/risk_result/claims")
def claims_list(
    risk_id: int | str | None = Query(default=None),
    clause_id: int | str | None = Query(default=None),
    operator: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    return _service().handover_records(
        risk_id=risk_id, clause_id=clause_id, operator=operator, status=status)


@router.get("/risk_result/ownership")
def ownership_list(
    risk_id: int | str | None = Query(default=None),
    clause_id: int | str | None = Query(default=None),
    operator: str | None = Query(default=None),
) -> dict[str, Any]:
    return _service().handover_records(risk_id=risk_id, clause_id=clause_id, operator=operator)


@router.get("/risk_result/ownership/{risk_id}")
def ownership_by_risk(risk_id: int | str) -> dict[str, Any]:
    return _service().handover_records(risk_id=risk_id)


# ---------------------------------------------------------------------------
# 条款抽取侧发起接办：沿用同一匹配解释与记录身份
# ---------------------------------------------------------------------------
@router.post("/clause/{clause_id}/handover")
def clause_handover(clause_id: int, body: HandoverBody) -> dict[str, Any]:
    service = service_for("clause")
    assert service is not None
    return service.handover_risk(clause_id, body.to_dict())


@router.post("/clause/{clause_id}/risk-handover")
def clause_risk_handover(clause_id: int, body: HandoverBody) -> dict[str, Any]:
    service = service_for("clause")
    assert service is not None
    return service.handover_risk(clause_id, body.to_dict())


@router.post("/clause/{clause_id}/takeover")
def clause_takeover(clause_id: int, body: HandoverBody) -> dict[str, Any]:
    service = service_for("clause")
    assert service is not None
    return service.handover_risk(clause_id, body.to_dict())


@router.post("/clause/{clause_id}/continue")
def clause_continue(clause_id: int, body: HandoverBody) -> dict[str, Any]:
    service = service_for("clause")
    assert service is not None
    return service.continue_risk(clause_id, body.to_dict())
