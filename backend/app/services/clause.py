"""条款抽取领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService


class ClauseService(BaseModuleService):
    def after_create(self, entry):
        from app.model import classify
        from app.store import store
        text = entry.get("条款内容", "")
        if text:
            result = classify(text)
            rr = store.rows("risk_result")
            rid = max((int(r.get("id", 0)) for r in rr), default=0) + 1
            risk = {"id": rid, "评估编号": f"RS-{rid}", "条款编号": entry.get("条款编号",""),
                "风险等级": result["category"], "置信度值": str(result["confidence"]),
                "负责人": entry.get("负责人",""), "附注": "",
                # 合同归属随条款带入风险评估，供领用/接办做跨合同边界核对。
                "关联合同": entry.get("关联合同", ""),
                "status": "草稿", "pending": True, "abnormal": result["confidence"] < 0.5}
            # 复用条款登记事务的连接持久化这条派生风险，避免跨模块写入丢失。
            store.append_rows("risk_result", [risk])

    def handover_risk(self, clause_id: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """条款抽取发起风险领用/接办。

        与风险评估查询页共用 ``matching`` 的匹配解释与记录身份：
        条款上下文只补充合同归属与条款编号边界，领取目标仍由凭据里的
        风险记录 id 决定，避免同编号的其他合同（如合同 B）被误领取。
        """
        from app.services.risk_result import RiskResultService
        from app.store import store

        clause = store.find(self.MODULE, clause_id)
        if clause is None:
            return {"ok": False, "code": "CLAUSE_NOT_FOUND",
                    "message": f"条款 {clause_id} 不存在或已归档，无法发起接办"}
        merged = dict(payload or {})
        merged.setdefault("clause_id", clause_id)
        merged.setdefault("contract", clause.get("关联合同", ""))
        merged.setdefault("clause_code", clause.get("条款编号", ""))
        merged.setdefault("source", "clause-old-list")
        risk_service = RiskResultService()
        # 动作语义为「接续」时走失败后的接续办理，其余走凭据领用。
        action = str(merged.get("action") or "")
        if action in {"接续办理", "继续复核", "接续复核", "继续", "resume", "continue"} or merged.get("resume"):
            return risk_service.continue_selection(merged)
        return risk_service.claim_selected(merged)

    def continue_risk(self, clause_id: int, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """条款抽取在原选择失效后，从实际选中的风险接着办理原复核。"""
        from app.services.risk_result import RiskResultService
        from app.store import store

        clause = store.find(self.MODULE, clause_id)
        if clause is None:
            return {"ok": False, "code": "CLAUSE_NOT_FOUND",
                    "message": f"条款 {clause_id} 不存在或已归档，无法接续办理"}
        merged = dict(payload or {})
        merged.setdefault("clause_id", clause_id)
        merged.setdefault("contract", clause.get("关联合同", ""))
        merged.setdefault("clause_code", clause.get("条款编号", ""))
        merged.setdefault("source", "clause-continue")
        return RiskResultService().continue_selection(merged)

    def run_action(self, entry_id: int, action: str):
        """通用动作入口：条款侧的领用/接办动作词分派到跨模块交接。"""
        from app.services.risk_result import HANDOVER_ACTIONS

        if action and action.strip() in HANDOVER_ACTIONS:
            outcome = self.handover_risk(entry_id, {"action": action.strip()})
            if outcome.get("ok"):
                return outcome, str(outcome.get("message", ""))
            return None, str(outcome.get("message", ""))
        return super().run_action(entry_id, action)

    MODULE = "clause"
    ENTITY = "条款"
    OPERATION_TERM = "条款确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["条款编号", "条款内容", "条款分类", "关联合同", "负责人", "附注"]
    REQUIRED_FIELDS = ["条款编号", "条款内容", "条款分类"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"条款确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
