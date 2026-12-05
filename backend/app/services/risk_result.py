"""风险评估领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

S11 风险查阅与证据交接：
- 列表/CSV 的匹配判断统一使用 :mod:`app.services.matching` 的旧版包含口径；
- 风险筛选对照件（``risk_evidence``）记录 CSV 使用的输入、规则指纹与
  实际取得的有序评估，为旧下载清单保留可辨认的筛选证据；
- 领取凭据（``risk_credential``）只指向清单当时选中的风险记录 id；
- 领用/接办（``risk_handover``）按记录身份落归属；原选择被更高人工结论
  替代或撤回导致接办失败时，可用同一匹配解释从当前实际选中的风险接续。
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.services.matching import (
    CSV_ROW_CAP,
    IDENTITY_RULE_ID,
    IDENTITY_RULE_LABEL,
    MATCH_RULE_ID,
    MATCH_RULE_LABEL,
    WORDING,
    apply_query,
    exact_code_match,
    filter_fingerprint,
    public_evidence_row,
)
from app.store import store

#: 交接类动作词表：通用动作接口与专用交接路由共用同一套分派。
HANDOVER_ACTIONS = {
    "领用",
    "领用风险",
    "领用选中风险",
    "领取风险",
    "发起接办",
    "风险接办",
    "接办",
    "办理接办",
    "接续办理",
    "继续复核",
    "接续复核",
}

EVIDENCE_MODULE = "risk_evidence"
CREDENTIAL_MODULE = "risk_credential"
HANDOVER_MODULE = "risk_handover"

#: 交接记录的有效归属状态（持续可查的风险归属）。
OWNERSHIP_STATUSES = ("已领用", "已接续", "已完成")
FAILED_STATUSES = ("领用失败", "接办失败")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _record_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def _first(payload: dict[str, Any], *keys: str) -> Any:
    """从平铺载荷或嵌套 ``credential`` 中按候选键取第一个非空值。"""
    nested = payload.get("credential")
    nested = nested if isinstance(nested, dict) else {}
    for key in keys:
        value = payload.get(key)
        if value is not None and str(value) != "":
            return value
        value = nested.get(key)
        if value is not None and str(value) != "":
            return value
    return None


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _review_reference_hit(original: str, risk: dict[str, Any]) -> bool:
    """人工复核「原评估结果」是否指向本风险。

    评估编号用包含匹配（编号本身有辨识度）；``risk:<id>`` 身份令牌按
    边界匹配，避免 risk:1 误命中 risk:10。
    """
    import re

    text = str(original or "").casefold()
    code = str(risk.get("评估编号", "") or "").strip().casefold()
    if code and code in text:
        return True
    for token in (f"risk:{risk.get('id')}", f"risk_result:{risk.get('id')}"):
        pattern = r"(?<![0-9a-z])" + re.escape(token.casefold()) + r"(?![0-9a-z])"
        if re.search(pattern, text):
            return True
    return False


class RiskResultService(BaseModuleService):
    MODULE = "risk_result"
    ENTITY = "风险评估"
    OPERATION_TERM = "评估确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["评估编号", "条款编号", "风险等级", "置信度值", "负责人", "附注"]
    REQUIRED_FIELDS = ["评估编号", "条款编号", "风险等级"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"评估确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        """通用动作入口：交接类动作词分派到身份领用流程，其余走状态流转骨架。"""
        if action and action.strip() in HANDOVER_ACTIONS:
            outcome = self.claim_selected({"risk_id": entry_id, "action": action.strip()})
            if outcome.get("ok"):
                return outcome, str(outcome.get("message", ""))
            return None, str(outcome.get("message", ""))
        return super().run_action(entry_id, action)

    # ------------------------------------------------------------------
    # 合同归属与人工结论替代判断（认领口径的核对边界）
    # ------------------------------------------------------------------
    def contract_of(self, risk: dict[str, Any]) -> str:
        """风险记录的合同归属：自带归属字段优先；否则按精确条款编号关联条款。"""
        for key in ("关联合同", "合同", "合同名称", "合同编号"):
            value = risk.get(key)
            if value is not None and str(value).strip():
                return str(value).strip()
        code = str(risk.get("条款编号", "") or "").strip()
        if code:
            linked = [
                clause
                for clause in store.rows("clause")
                if str(clause.get("条款编号", "") or "").strip() == code
                and str(clause.get("关联合同", "") or "").strip()
            ]
            if len(linked) == 1:
                return str(linked[0].get("关联合同")).strip()
        return ""

    def superseding_review(self, risk: dict[str, Any]) -> dict[str, Any] | None:
        """返回已给出最终结论并指向该风险的人工复核（更高结论替代旧评估）。"""
        for review in store.rows("review"):
            if not str(review.get("最终结论", "") or "").strip():
                continue
            if _review_reference_hit(review.get("原评估结果", ""), risk):
                return review
        return None

    def invalidation(self, risk: dict[str, Any]) -> dict[str, Any] | None:
        """选择失效原因：更高人工结论替代，或记录已撤回。"""
        review = self.superseding_review(risk)
        if review is not None:
            return {
                "code": "SELECTION_SUPERSEDED",
                "reason": "风险已被更高的人工复核结论替代",
                "review_id": review.get("id"),
                "review_no": review.get("复核编号", ""),
                "review_status": review.get("status", ""),
                "final_conclusion": review.get("最终结论", ""),
            }
        if risk.get("status") == "已撤回":
            return {
                "code": "SELECTION_WITHDRAWN",
                "reason": "风险评估记录已撤回",
                "review_id": None,
                "review_no": "",
                "review_status": risk.get("status", ""),
                "final_conclusion": "",
            }
        return None

    # ------------------------------------------------------------------
    # 风险筛选对照件
    # ------------------------------------------------------------------
    def _safe_filters(self, filters: dict[str, Any] | None) -> dict[str, str]:
        return {
            key: str(value).strip()
            for key, value in (filters or {}).items()
            if key in self.LIST_FIELDS and str(value or "").strip()
        }

    def build_evidence(
        self,
        *,
        filters: dict[str, Any] | None = None,
        keyword: str | None = None,
        status: str | None = None,
        selected_id: int | str | None = None,
        source: str = "query",
        persist: bool = True,
    ) -> dict[str, Any]:
        """生成风险筛选对照件：同一套查询判断 + 指纹 + 实际取得的评估快照。"""
        safe_filters = self._safe_filters(filters)
        rows = apply_query(
            store.rows(self.MODULE),
            filters=safe_filters,
            keyword=keyword,
            status=status,
            list_fields=self.LIST_FIELDS,
        )
        items = [public_evidence_row(row, self.LIST_FIELDS) for row in rows]
        ordered_ids = [row.get("id") for row in rows]
        inputs: dict[str, Any] = dict(safe_filters)
        if keyword:
            inputs["keyword"] = keyword
        if status:
            inputs["status"] = status
        fingerprint = filter_fingerprint(inputs=inputs, ordered_ids=ordered_ids)
        evidence_id = "EVD-" + fingerprint.split(":", 1)[1][:10].upper()
        selected = None
        selected_id_int = _as_int(selected_id)
        if selected_id is not None:
            selected = next(
                (item for item in items if item.get("id") == selected_id_int or str(item.get("id")) == str(selected_id)),
                None,
            )
        artifact = {
            "ok": True,
            "artifact": "风险筛选对照件",
            "evidence_id": evidence_id,
            "rule": {
                "id": MATCH_RULE_ID,
                "label": MATCH_RULE_LABEL,
                "boundary": WORDING["rule_boundary"],
                "identity_rule": {"id": IDENTITY_RULE_ID, "label": IDENTITY_RULE_LABEL},
            },
            "inputs": inputs,
            "csv": {
                "endpoint": "/api/risk_result/export",
                "inputs": inputs,
                "row_cap": CSV_ROW_CAP,
                "order": "仓库记录插入顺序；过滤后保持原顺序",
                "columns": ["id", *self.LIST_FIELDS, "status"],
                "escaping": "UTF-8 BOM；lineterminator=\\n；以 = + - @ 开头的单元格前加单引号",
            },
            "total": len(rows),
            "ordered_ids": ordered_ids,
            "items": items,
            "selected_id": selected.get("id") if selected else None,
            "selected": selected,
            "fingerprint": fingerprint,
            "source": source,
            "created_at": _now(),
        }
        if persist:
            self._upsert(EVIDENCE_MODULE, evidence_id, artifact, key_field="evidence_id")
        return artifact

    def get_evidence(self, evidence_id: str) -> dict[str, Any] | None:
        return next(
            (row for row in store.rows(EVIDENCE_MODULE) if row.get("evidence_id") == evidence_id),
            None,
        )

    # ------------------------------------------------------------------
    # 领取凭据
    # ------------------------------------------------------------------
    def issue_credential(self, payload: dict[str, Any]) -> dict[str, Any]:
        """为旧清单中选中的某条风险签发只指向其记录 id 的领取凭据。"""
        evidence = None
        evidence_id = _first(payload, "evidence_id")
        filters = _first(payload, "filters") or {}
        if not isinstance(filters, dict):
            filters = {}
        if evidence_id:
            evidence = self.get_evidence(str(evidence_id))
            if evidence is None:
                return self._fail("EVIDENCE_NOT_FOUND", f"筛选对照件 {evidence_id} 不存在，无法签发领取凭据")
            filters = filters or evidence.get("inputs", {})
        risk_id = _first(payload, "risk_id", "record_id", "selected_id", "id")
        if risk_id is None and evidence is not None:
            risk_id = evidence.get("selected_id")
        risk = self._find_risk(risk_id)
        if risk is None:
            return self._fail(
                "TARGET_NOT_FOUND",
                f"领取凭据无法指向风险评估 id={risk_id}：记录不存在或已归档",
            )
        if evidence is None and filters:
            evidence = self.build_evidence(
                filters=filters,
                selected_id=risk["id"],
                source=str(payload.get("source") or "credential"),
            )
        raw = f"{risk['id']}|{evidence['fingerprint'] if evidence else ''}|{_now()}"
        credential_id = "CRD-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10].upper()
        credential = {
            "credential_id": credential_id,
            "token": credential_id,
            "kind": "risk-claim-credential",
            "status": "有效",
            "risk_id": risk["id"],
            "评估编号": risk.get("评估编号", ""),
            "条款编号": risk.get("条款编号", ""),
            "关联合同": self.contract_of(risk),
            "evidence_id": evidence["evidence_id"] if evidence else None,
            "filters": evidence.get("inputs", filters) if evidence else filters,
            "fingerprint": evidence["fingerprint"] if evidence else filter_fingerprint(
                inputs=filters, ordered_ids=[risk["id"]]
            ),
            "operator": _first(payload, "operator", "handler", "经办人") or "",
            "source": str(payload.get("source") or "query"),
            "issued_at": _now(),
            "wording": WORDING["credential_scope"],
        }
        self._upsert(CREDENTIAL_MODULE, credential_id, credential, key_field="credential_id")
        return {
            "ok": True,
            "code": "CREDENTIAL_ISSUED",
            "message": f"领取凭据 {credential_id} 只指向风险评估 {risk.get('评估编号', '')}（记录 id={risk['id']}）",
            "credential": credential,
            "evidence": evidence,
        }

    def get_credential(self, credential_id: str) -> dict[str, Any] | None:
        return next(
            (row for row in store.rows(CREDENTIAL_MODULE)
             if row.get("credential_id") == credential_id or row.get("token") == credential_id),
            None,
        )

    # ------------------------------------------------------------------
    # 领用 / 接办
    # ------------------------------------------------------------------
    def claim_selected(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """按领取凭据（或清单行 id）领用选中的风险记录。

        身份解析严格走记录 id；编号与筛选快照只用于核对和漂移说明。
        """
        payload = dict(payload or {})
        operator = str(_first(payload, "operator", "handler", "经办人") or "")
        source = str(_first(payload, "source") or "api")
        clause_id = _as_int(_first(payload, "clause_id"))
        context_contract = _first(payload, "contract", "关联合同", "合同")
        context_code = _first(payload, "clause_code", "条款编号")

        clause = None
        if clause_id is not None:
            clause = store.find("clause", clause_id)
            if clause is not None:
                context_contract = context_contract or clause.get("关联合同")
                context_code = context_code or clause.get("条款编号")

        credential = None
        credential_ref = _first(payload, "credential_id", "token", "credential")
        if isinstance(credential_ref, dict):
            credential = credential_ref
            credential_id = credential.get("credential_id") or credential.get("token")
        elif credential_ref is not None:
            credential_id = str(credential_ref)
            credential = self.get_credential(credential_id)
            if credential is None and str(credential_ref).startswith("CRD-"):
                return self._fail("CREDENTIAL_NOT_FOUND", f"领取凭据 {credential_ref} 不存在或已失效")
        else:
            credential_id = None

        target_id = _first(payload, "risk_id", "record_id", "selected_id", "id")
        if target_id is None and credential is not None:
            target_id = credential.get("risk_id")
        target = self._find_risk(target_id)

        # 凭据范围核对：凭据只能指向原选中记录，显式 id 不得改指。
        if credential is not None and credential.get("risk_id") is not None:
            cred_risk_id = _as_int(credential.get("risk_id"))
            req_risk_id = _as_int(target_id) if target_id is not None else None
            if req_risk_id is not None and cred_risk_id is not None and req_risk_id != cred_risk_id:
                return self._record_failure(
                    payload,
                    code="CREDENTIAL_SCOPE_MISMATCH",
                    message=f"{WORDING['credential_scope']}（凭据指向 id={cred_risk_id}，请求指向 id={req_risk_id}）",
                    target=self._find_risk(cred_risk_id),
                    operator=operator,
                    source=source,
                    clause_id=clause_id,
                    credential_id=credential_id,
                )
            if target is None:
                target = self._find_risk(cred_risk_id)
                target_id = cred_risk_id

        if target is None:
            return self._record_failure(
                payload,
                code="TARGET_NOT_FOUND",
                message=f"领取凭据指向的风险评估 id={target_id} 不存在或已归档，不能领用",
                target=None,
                operator=operator,
                source=source,
                clause_id=clause_id,
                credential_id=credential_id,
            )

        contract = str(context_contract or self.contract_of(target) or "").strip()
        target_contract = self.contract_of(target)
        if context_contract and target_contract and str(context_contract).strip() != target_contract:
            return self._record_failure(
                payload,
                code="CONTRACT_MISMATCH",
                message=(
                    f"{WORDING['contract_mismatch']}：发起合同为「{context_contract}」，"
                    f"凭据指向的 {target.get('评估编号', '')} 归属「{target_contract}」（id={target['id']}）"
                ),
                target=target,
                operator=operator,
                source=source,
                clause_id=clause_id,
                credential_id=credential_id,
                contract=contract,
            )

        # 选择失效：更高人工结论替代 / 已撤回。
        invalidation = self.invalidation(target)
        if invalidation is not None:
            outcome = self._record_failure(
                payload,
                code=invalidation["code"],
                message=self._invalidation_message(target, invalidation),
                target=target,
                operator=operator,
                source=source,
                clause_id=clause_id,
                credential_id=credential_id,
                contract=contract,
                invalidation=invalidation,
            )
            outcome["superseded_by"] = invalidation
            outcome["resume"] = {
                "method": "POST",
                "endpoint": "/api/risk_result/continue",
                "payload": {
                    "credential_id": credential_id,
                    "evidence_id": (credential or {}).get("evidence_id"),
                    "risk_id": target["id"],
                    "filters": (credential or {}).get("filters"),
                    "clause_id": clause_id,
                    "contract": contract or target_contract,
                    "operator": operator,
                    "source": "continue-after-failure",
                },
            }
            return outcome

        # 旧清单快照漂移说明（后补同号风险等）：不改变 id 身份，只留对照证据。
        drift = self._drift_for(credential, payload, target)

        # 幂等 / 归属冲突：同一风险已有有效归属。
        existing = self._active_ownership(target["id"])
        if existing is not None:
            if not operator or not existing.get("operator") or existing.get("operator") == operator:
                return {
                    "ok": True,
                    "code": "ALREADY_CLAIMED",
                    "message": f"风险评估 {target.get('评估编号', '')} 已存在领用回执 {existing.get('单号')}，凭据身份一致，直接返回原归属",
                    "receipt": existing.get("单号"),
                    "claim": existing,
                    "target": self._brief(target, contract),
                    "drift": drift,
                }
            return self._record_failure(
                payload,
                code="OWNED_BY_OTHER",
                message=f"风险评估 {target.get('评估编号', '')} 已由「{existing.get('operator')}」领用（{existing.get('单号')}），不能重复领取",
                target=target,
                operator=operator,
                source=source,
                clause_id=clause_id,
                credential_id=credential_id,
                contract=contract,
                extra={"existing_ownership": existing},
            )

        claim = self._persist_handover(
            kind="领用",
            status="已领用",
            code="CLAIMED",
            target=target,
            operator=operator,
            source=source,
            clause_id=clause_id,
            clause=clause,
            credential_id=credential_id,
            evidence_id=(credential or {}).get("evidence_id") if credential else _first(payload, "evidence_id"),
            contract=contract or target_contract,
            message=f"经办人{('「' + operator + '」') if operator else ''}已领用风险评估 {target.get('评估编号', '')}（记录 id={target['id']}）",
            event="领用回执",
        )
        self._stamp_risk_ownership(target["id"], claim.get("单号", ""), operator)
        return {
            "ok": True,
            "code": "CLAIMED",
            "message": claim["message"],
            "receipt": claim["单号"],
            "claim": claim,
            "target": self._brief(target, claim.get("关联合同", "")),
            "drift": drift,
        }

    def continue_selection(self, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """选择失效后的接续办理：沿用同一匹配解释，从当前实际选中的风险接着复核。"""
        payload = dict(payload or {})
        operator = str(_first(payload, "operator", "handler", "经办人") or "")
        source = str(_first(payload, "source") or "continue")
        clause_id = _as_int(_first(payload, "clause_id"))
        clause = store.find("clause", clause_id) if clause_id is not None else None
        context_contract = _first(payload, "contract", "关联合同") or (clause or {}).get("关联合同")
        context_code = _first(payload, "clause_code", "条款编号") or (clause or {}).get("条款编号")

        credential = None
        credential_ref = _first(payload, "credential_id", "token")
        if credential_ref is not None:
            credential = self.get_credential(str(credential_ref))
        evidence_id = _first(payload, "evidence_id") or (credential or {}).get("evidence_id")
        evidence = self.get_evidence(str(evidence_id)) if evidence_id else None
        filters = _first(payload, "filters")
        if not isinstance(filters, dict):
            filters = (credential or {}).get("filters") or (evidence or {}).get("inputs") or {}

        original_id = _as_int(_first(payload, "risk_id", "record_id", "original_risk_id"))
        if original_id is None and credential is not None:
            original_id = _as_int(credential.get("risk_id"))
        original = self._find_risk(original_id) if original_id is not None else None

        # 用旧清单同一套查询口径重算当前候选（保持顺序），并刷新对照件指纹。
        current_rows = apply_query(
            store.rows(self.MODULE),
            filters=self._safe_filters(filters),
            keyword=(filters or {}).get("keyword") if isinstance(filters, dict) else None,
            status=(filters or {}).get("status") if isinstance(filters, dict) else None,
            list_fields=self.LIST_FIELDS,
        )
        continuation, resolve_reason = self._resolve_continuation(
            current_rows, original, context_contract, context_code
        )
        if continuation is None:
            return self._fail(
                "NO_CONTINUATION_TARGET",
                "旧清单的匹配解释在当前数据下没有任何可接续的风险记录，请重新筛选后发起接办",
                extra={"filters": filters, "original_risk_id": original_id},
            )

        invalidation = self.invalidation(continuation)
        if invalidation is not None and continuation.get("id") == (original or {}).get("id"):
            # 原记录仍失效且没有找到替代候选：把失败原因原样返回。
            failed = self._record_failure(
                payload,
                code=invalidation["code"],
                message=self._invalidation_message(continuation, invalidation),
                target=continuation,
                operator=operator,
                source=source,
                clause_id=clause_id,
                credential_id=(credential or {}).get("credential_id"),
                contract=str(context_contract or self.contract_of(continuation)),
                invalidation=invalidation,
            )
            failed["resolve_reason"] = resolve_reason
            return failed

        contract = str(context_contract or self.contract_of(continuation) or "").strip()

        # 接续重试幂等：实际选中的风险已有有效归属时，直接返回原交接单，
        # 不重复制造归属记录（避免 latest-wins 归属表被重复接续覆盖）。
        existing_owner = self._active_ownership(continuation["id"])
        if existing_owner is not None:
            if not operator or not existing_owner.get("operator") or existing_owner.get("operator") == operator:
                return {
                    "ok": True,
                    "code": "ALREADY_CONTINUED",
                    "message": (
                        f"实际选中的风险评估 {continuation.get('评估编号', '')}（id={continuation['id']}）"
                        f"已有交接回执 {existing_owner.get('单号')}，接续办理幂等返回原归属"
                    ),
                    "receipt": existing_owner.get("单号"),
                    "claim": existing_owner,
                    "continuation": self._brief(continuation, contract),
                    "original_target": self._brief(original) if original else None,
                    "resolve_reason": resolve_reason,
                    "repeated": True,
                    "current_matches": [self._brief(row, self.contract_of(row)) for row in current_rows],
                }
            return self._fail(
                "OWNED_BY_OTHER",
                f"实际选中的风险评估 {continuation.get('评估编号', '')} 已由「{existing_owner.get('operator')}」"
                f"交接（{existing_owner.get('单号')}），不能重复接续",
                extra={"existing_ownership": existing_owner,
                       "continuation": self._brief(continuation, contract)},
            )

        claim = self._persist_handover(
            kind="接续办理",
            status="已接续",
            code="CONTINUED",
            target=continuation,
            operator=operator,
            source=source,
            clause_id=clause_id,
            clause=clause,
            credential_id=(credential or {}).get("credential_id"),
            evidence_id=evidence_id,
            contract=contract,
            message=(
                f"原选中风险 id={original_id} 选择失效，已按同一匹配解释从实际选中的"
                f"风险评估 {continuation.get('评估编号', '')}（id={continuation['id']}，"
                f"归属「{contract or '未标注'}」）接着办理原复核"
            ),
            event="接续回执",
            extra={"continues_from_risk_id": original_id, "resolve_reason": resolve_reason},
        )
        self._stamp_risk_ownership(continuation["id"], claim["单号"], operator)
        return {
            "ok": True,
            "code": "CONTINUED",
            "message": claim["message"],
            "receipt": claim["单号"],
            "claim": claim,
            "continuation": self._brief(continuation, contract),
            "original_target": self._brief(original) if original else None,
            "resolve_reason": resolve_reason,
            "current_matches": [self._brief(row, self.contract_of(row)) for row in current_rows],
        }

    def complete_handover(self, handover_id: int | str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """把一次领用/接续交接标记为已完成，归属记录持续可查。"""
        payload = payload or {}
        with store.edit(HANDOVER_MODULE):
            records = store.rows(HANDOVER_MODULE)
            record = next(
                (r for r in records if r.get("id") == _as_int(handover_id) or r.get("单号") == str(handover_id)),
                None,
            )
            if record is None:
                return self._fail("HANDOVER_NOT_FOUND", f"交接记录 {handover_id} 不存在")
            record["status"] = "已完成"
            record["completed_at"] = _now()
            record.setdefault("events", []).append(
                {"at": _now(), "event": "复核完成", "operator": str(payload.get("operator") or "")}
            )
            return {"ok": True, "code": "COMPLETED", "message": f"交接单 {record.get('单号')} 已完成，风险归属持续可查", "claim": record}

    def handover_records(
        self,
        *,
        risk_id: int | str | None = None,
        clause_id: int | str | None = None,
        operator: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        """交接/归属查询：明细记录 + 每条风险当前有效归属。"""
        records = list(store.rows(HANDOVER_MODULE))
        if risk_id is not None:
            wanted = _as_int(risk_id)
            records = [r for r in records if r.get("risk_id") == wanted or str(r.get("risk_id")) == str(risk_id)]
        if clause_id is not None:
            wanted = _as_int(clause_id)
            records = [r for r in records if r.get("clause_id") == wanted]
        if operator:
            records = [r for r in records if r.get("operator") == operator]
        if status:
            records = [r for r in records if r.get("status") == status]
        ownership: dict[Any, dict[str, Any]] = {}
        for record in store.rows(HANDOVER_MODULE):
            if record.get("status") in OWNERSHIP_STATUSES and record.get("risk_id") is not None:
                ownership[record["risk_id"]] = record
        return {
            "ok": True,
            "module": HANDOVER_MODULE,
            "total": len(records),
            "records": records,
            "ownership": list(ownership.values()),
            "ownership_by_risk": {str(k): v for k, v in ownership.items()},
        }

    # ------------------------------------------------------------------
    # 内部辅助
    # ------------------------------------------------------------------
    def _find_risk(self, risk_id: Any) -> dict[str, Any] | None:
        if risk_id is None or str(risk_id).strip() == "":
            return None
        wanted = _as_int(risk_id)
        rows = store.rows(self.MODULE)
        if wanted is not None:
            target = next((row for row in rows if row.get("id") == wanted), None)
            if target is not None:
                return target
        return next((row for row in rows if str(row.get("id")) == str(risk_id)), None)

    @staticmethod
    def _brief(risk: dict[str, Any] | None, contract: str = "") -> dict[str, Any] | None:
        if risk is None:
            return None
        return {
            "id": risk.get("id"),
            "评估编号": risk.get("评估编号", ""),
            "条款编号": risk.get("条款编号", ""),
            "风险等级": risk.get("风险等级", ""),
            "置信度值": risk.get("置信度值", ""),
            "状态": risk.get("status", ""),
            "关联合同": contract or risk.get("关联合同", ""),
        }

    def _upsert(self, module: str, key_value: str, record: dict[str, Any], *, key_field: str) -> None:
        with store.edit(module):
            rows = store.rows(module)
            for index, existing in enumerate(rows):
                if existing.get(key_field) == key_value:
                    rows[index] = record
                    return
            rows.append(record)

    def _persist_handover(
        self,
        *,
        kind: str,
        status: str,
        code: str,
        target: dict[str, Any],
        operator: str,
        source: str,
        clause_id: int | None,
        clause: dict[str, Any] | None,
        credential_id: str | None,
        evidence_id: str | None,
        contract: str,
        message: str,
        event: str,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with store.edit(HANDOVER_MODULE):
            records = store.rows(HANDOVER_MODULE)
            handover_id = _record_id(records)
            claim = {
                "id": handover_id,
                "单号": f"HO-{handover_id:04d}",
                "kind": kind,
                "status": status,
                "code": code,
                "operator": operator,
                "source": source,
                "risk_id": target.get("id"),
                "评估编号": target.get("评估编号", ""),
                "条款编号": target.get("条款编号", ""),
                "风险等级": target.get("风险等级", ""),
                "置信度值": target.get("置信度值", ""),
                "关联合同": contract or self.contract_of(target),
                "clause_id": clause_id,
                "clause_no": (clause or {}).get("条款编号", ""),
                "clause_contract": (clause or {}).get("关联合同", ""),
                "credential_id": credential_id,
                "evidence_id": evidence_id,
                "message": message,
                "created_at": _now(),
                "events": [{"at": _now(), "event": event, "detail": message}],
            }
            if extra:
                claim.update(extra)
            records.append(claim)
            return claim

    def _record_failure(
        self,
        payload: dict[str, Any],
        *,
        code: str,
        message: str,
        target: dict[str, Any] | None,
        operator: str,
        source: str,
        clause_id: int | None,
        credential_id: str | None,
        contract: str = "",
        invalidation: dict[str, Any] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """领用/接办失败也留痕（接办失败记录），保证证据链可查。"""
        claim = self._persist_handover(
            kind="领用/接办",
            status="接办失败",
            code=code,
            target=target or {"id": None, "评估编号": "", "条款编号": ""},
            operator=operator,
            source=source,
            clause_id=clause_id,
            clause=store.find("clause", clause_id) if clause_id is not None else None,
            credential_id=credential_id,
            evidence_id=_first(payload, "evidence_id"),
            contract=contract,
            message=message,
            event="接办失败",
            extra={"invalidation": invalidation, **(extra or {})},
        )
        result = {
            "ok": False,
            "code": code,
            "message": message,
            "claim": claim,
            "target": self._brief(target, contract),
        }
        if extra:
            result.update(extra)
        return result

    def _active_ownership(self, risk_id: int | str) -> dict[str, Any] | None:
        for record in reversed(store.rows(HANDOVER_MODULE)):
            if record.get("risk_id") == risk_id and record.get("status") in OWNERSHIP_STATUSES:
                return record
        return None

    def _stamp_risk_ownership(self, risk_id: int, receipt_no: str, operator: str) -> None:
        try:
            with store.edit(self.MODULE):
                rows = store.rows(self.MODULE)
                target = next((row for row in rows if row.get("id") == risk_id), None)
                if target is not None:
                    target["领用单号"] = receipt_no
                    target["领用人"] = operator
                    target["领用时间"] = _now()
        except Exception:  # 归属注册表才是权威，盖章失败不影响交接结果
            pass

    def _drift_for(self, credential: dict[str, Any] | None, payload: dict[str, Any], target: dict[str, Any]) -> dict[str, Any] | None:
        """对比旧清单快照与当前同一筛选解释的结果，标注补入/移除。"""
        evidence_id = (credential or {}).get("evidence_id") or _first(payload, "evidence_id")
        snapshot = self.get_evidence(str(evidence_id)) if evidence_id else None
        filters = (credential or {}).get("filters") or (snapshot or {}).get("inputs")
        if not filters:
            return None
        current = self.build_evidence(filters=filters, source="drift-check", persist=False)
        snapshot_ids = list((snapshot or {}).get("ordered_ids") or (credential or {}).get("ordered_ids") or [])
        current_ids = current["ordered_ids"]
        if not snapshot_ids:
            return {"changed": False, "snapshot_ids": current_ids, "current_ids": current_ids}
        added = [rid for rid in current_ids if rid not in snapshot_ids]
        removed = [rid for rid in snapshot_ids if rid not in current_ids]
        return {
            "changed": bool(added or removed),
            "rule": MATCH_RULE_ID,
            "snapshot_ids": snapshot_ids,
            "current_ids": current_ids,
            "added_ids": added,
            "removed_ids": removed,
            "credential_target_id": target.get("id"),
            "note": WORDING["drift"] if (added or removed) else "筛选结果与旧清单快照一致",
        }

    def _resolve_continuation(
        self,
        current_rows: list[dict[str, Any]],
        original: dict[str, Any] | None,
        context_contract: Any,
        context_code: Any,
    ) -> tuple[dict[str, Any] | None, str]:
        """从当前实际选中的风险中确定接续目标（身份/精确编号/合同边界）。"""
        if original is not None and self.invalidation(original) is None and original in current_rows:
            return original, "original-still-valid"
        code = str((original or {}).get("条款编号", "") or context_code or "").strip()
        contract = str(context_contract or (self.contract_of(original) if original else "") or "").strip()
        same_code = [row for row in current_rows if exact_code_match(code, row.get("条款编号", ""))] if code else []
        if contract:
            narrowed = [row for row in same_code if self.contract_of(row) == contract]
            if narrowed:
                same_code = narrowed
        if same_code:
            # 同一条款身份下当前实际记录（含旧清单之后补入的同号高风险），
            # 取最新入库的一条作为「实际选中」，绝不按部分编号跨合同取。
            chosen = max(same_code, key=lambda row: _as_int(row.get("id")) or 0)
            return chosen, "exact-code+contract-latest" if contract else "exact-code-latest"
        if current_rows:
            return current_rows[0], "first-current-query-match"
        return None, "no-current-match"

    @staticmethod
    def _invalidation_message(risk: dict[str, Any], invalidation: dict[str, Any]) -> str:
        if invalidation["code"] == "SELECTION_SUPERSEDED":
            return (
                f"{WORDING['superseded']}：{risk.get('评估编号', '')}（id={risk.get('id')}）"
                f"已被人工复核 {invalidation.get('review_no') or invalidation.get('review_id')} 的"
                f"最终结论「{invalidation.get('final_conclusion', '')}」替代；"
                f"领取凭据仍只指向该旧记录，本次接办失败，可调用 continue 从实际选中的风险接续。"
            )
        return f"风险评估 {risk.get('评估编号', '')}（id={risk.get('id')}）状态为已撤回，选择失效，不能继续接办。"

    @staticmethod
    def _fail(code: str, message: str, *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        result = {"ok": False, "code": code, "message": message}
        if extra:
            result.update(extra)
        return result
