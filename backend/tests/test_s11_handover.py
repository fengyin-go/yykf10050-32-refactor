"""S11 风险查阅与证据交接验收测试。

覆盖任务叙事中的关键不变量：
- 列表/CSV 的旧版包含口径与分页/转义不变（共用 matching 判断）；
- 部分编号同时命中两份合同的近似编号；
- 领取凭据只指向原选中记录 id，后补同号高风险不顶替；
- 更高人工结论替代后接办失败，可从实际选中风险接续；
- 同编号的合同 B 不被误领取，风险归属持续可查。

测试使用每个用例独立的临时 sqlite，并在结束后恢复全局 store 路径，
避免与仓外验收材料或仓库自带测试互相污染。
"""
from __future__ import annotations

import os

import pytest

from app.services import SERVICES
from app.services.matching import (
    MATCH_RULE_ID,
    apply_query,
    csv_safe_cell,
    contains_match,
    exact_code_match,
)
from app.store import Store, store


@pytest.fixture
def isolated_store(tmp_path):
    original_env = os.environ.get("WORKBENCH_DB")
    db_path = tmp_path / "s11-handover.sqlite3"
    os.environ["WORKBENCH_DB"] = str(db_path)
    # Store.__init__ 会按 WORKBENCH_DB 定位文件并建表播种。
    Store.__init__(store)
    yield store
    if original_env is None:
        os.environ.pop("WORKBENCH_DB", None)
    else:
        os.environ["WORKBENCH_DB"] = original_env
    Store.__init__(store)


def _svc(key: str):
    return SERVICES[key]


class TestMatchingBoundary:
    def test_legacy_substring_casefold_parity(self):
        rows = [
            {"id": 1, "条款编号": "HT-A-2026-007"},
            {"id": 2, "条款编号": "HT-B-2026-007"},
            {"id": 3, "条款编号": "HT-A-2026-007-补"},
        ]
        matched = apply_query(rows, filters={"条款编号": "007"}, list_fields=["条款编号"])
        assert [r["id"] for r in matched] == [1, 2, 3]
        # 大小写不敏感 + 去空白
        assert contains_match("  HT-A ", "HT-A-2026-007")
        assert not contains_match("008", "HT-A-2026-007")
        # 认领口径是精确等值，部分编号不会跨合同认领
        assert exact_code_match("HT-A-2026-007", "HT-A-2026-007")
        assert not exact_code_match("007", "HT-B-2026-007")

    def test_csv_legacy_escaping_unchanged(self):
        assert csv_safe_cell("=0.92") == "'=0.92"
        assert csv_safe_cell("+1") == "'+1"
        assert csv_safe_cell("-0.5") == "'-0.5"
        assert csv_safe_cell("@x") == "'@x"
        assert csv_safe_cell("正常文本") == "正常文本"
        assert csv_safe_cell(None) == ""

    def test_rule_identity_documented(self):
        assert MATCH_RULE_ID == "contains-casefold-v1"


class TestRiskHandoverScenario:
    def _seed_scenario(self):
        clause_a, missing = _svc("clause").create_entry({
            "条款编号": "HT-A-2026-007",
            "条款内容": "违约方承担违约金赔偿，负不可撤销连带责任，守约方可单方终止。",
            "条款分类": "违约责任", "关联合同": "合同A", "负责人": "经办人甲",
        })
        assert missing == []
        clause_b, missing = _svc("clause").create_entry({
            "条款编号": "HT-B-2026-007",
            "条款内容": "违约方承担违约金赔偿，负不可撤销连带责任，守约方可单方终止。",
            "条款分类": "违约责任", "关联合同": "合同B", "负责人": "经办人乙",
        })
        assert missing == []
        # 条款抽取派生的风险必须真正落库并带合同归属
        auto_a = next(r for r in store.rows("risk_result")
                      if r["条款编号"] == "HT-A-2026-007" and r.get("关联合同") == "合同A")
        auto_b = next(r for r in store.rows("risk_result")
                      if r["条款编号"] == "HT-B-2026-007" and r.get("关联合同") == "合同B")

        def risk(values):
            entry, missing = _svc("risk_result").create_entry(values)
            assert entry is not None and missing == []
            return entry

        ra = risk({"评估编号": "RISK-A-007-SEL", "条款编号": "HT-A-2026-007",
                   "风险等级": "中", "置信度值": "0.620", "负责人": "经办人甲",
                   "关联合同": "合同A"})
        rb = risk({"评估编号": "RISK-B-007", "条款编号": "HT-B-2026-007",
                   "风险等级": "高", "置信度值": "0.880", "关联合同": "合同B"})
        req = risk({"评估编号": "RISK-LEGACY-EQ", "条款编号": "HT-A-2026-007",
                    "风险等级": "高", "置信度值": "=0.92", "关联合同": "合同A"})
        return dict(clause_a=clause_a, clause_b=clause_b, auto_a=auto_a, auto_b=auto_b,
                    ra=ra, rb=rb, req=req)

    def test_list_pagination_total_unchanged(self, isolated_store):
        self._seed_scenario()
        svc = _svc("risk_result")
        page1, total = svc.list_entries(filters={"条款编号": "007"}, page=1, size=2)
        page2, total2 = svc.list_entries(filters={"条款编号": "007"}, page=2, size=2)
        assert total == total2 == 5
        assert len(page1) == 2 and len(page2) == 2
        assert {r["id"] for r in page1}.isdisjoint(r["id"] for r in page2)

    def test_evidence_credential_claim_and_resume(self, isolated_store):
        ctx = self._seed_scenario()
        risk_svc = _svc("risk_result")
        clause_svc = _svc("clause")
        ra, rb = ctx["ra"], ctx["rb"]

        evidence = risk_svc.build_evidence(filters={"条款编号": "007"}, selected_id=ra["id"])
        assert evidence["total"] == 5
        assert evidence["ordered_ids"][2] == ra["id"]
        assert evidence["selected"]["id"] == ra["id"]

        cred = risk_svc.issue_credential({
            "filters": {"条款编号": "007"}, "risk_id": ra["id"], "operator": "经办人甲"})
        assert cred["ok"] and cred["credential"]["risk_id"] == ra["id"]
        cred_id = cred["credential"]["credential_id"]

        # 领用回执前补入 A 的同号高风险
        r1, missing = risk_svc.create_entry({
            "评估编号": "RISK-A-007-NEW-HIGH", "条款编号": "HT-A-2026-007",
            "风险等级": "高", "置信度值": "0.970", "关联合同": "合同A"})
        assert missing == []

        claim = risk_svc.claim_selected({"credential_id": cred_id, "operator": "经办人甲"})
        assert claim["ok"] is True and claim["code"] == "CLAIMED"
        assert claim["claim"]["risk_id"] == ra["id"]  # 凭据不被后补记录顶替
        assert r1["id"] in claim["drift"]["added_ids"]

        # 更高的人工结论替代 RA
        review, missing = _svc("review").create_entry({
            "复核编号": "REVI-A-FINAL", "原评估结果": "RISK-A-007-SEL",
            "复核意见": "人工替代", "最终结论": "高风险（人工最终结论）"})
        assert missing == [] and review["id"]

        # 条款抽取从旧清单再次接办 -> 失败且带接续入口
        failed = clause_svc.handover_risk(ctx["clause_a"]["id"], {
            "credential_id": cred_id, "operator": "经办人甲"})
        assert failed["ok"] is False and failed["code"] == "SELECTION_SUPERSEDED"
        assert failed["target"]["id"] == ra["id"]
        assert failed["superseded_by"]["review_no"] == "REVI-A-FINAL"

        # 合同 A 上下文不得领取合同 B 的同段编号记录
        mismatch = clause_svc.handover_risk(ctx["clause_a"]["id"], {"risk_id": rb["id"]})
        assert mismatch["ok"] is False and mismatch["code"] == "CONTRACT_MISMATCH"

        # 失效后从实际选中的 A 侧最新同号风险（R1）接续
        continued = clause_svc.continue_risk(ctx["clause_a"]["id"], {"credential_id": cred_id})
        assert continued["ok"] is True and continued["code"] == "CONTINUED"
        assert continued["continuation"]["id"] == r1["id"]
        assert continued["continuation"]["id"] not in (rb["id"], ctx["auto_b"]["id"])

        # 归属持续可查，且合同 B 没有成功归属
        ownership = risk_svc.handover_records()
        owned = {item["risk_id"] for item in ownership["ownership"]}
        assert ra["id"] in owned and r1["id"] in owned
        assert rb["id"] not in owned and ctx["auto_b"]["id"] not in owned
        b_history = risk_svc.handover_records(risk_id=rb["id"])
        assert len(b_history["records"]) >= 1
        assert all(r["status"] == "接办失败" for r in b_history["records"])

    def test_credential_cannot_redirect_to_other_id(self, isolated_store):
        ctx = self._seed_scenario()
        risk_svc = _svc("risk_result")
        cred = risk_svc.issue_credential({"risk_id": ctx["ra"]["id"]})
        result = risk_svc.claim_selected({
            "credential_id": cred["credential"]["credential_id"],
            "risk_id": ctx["rb"]["id"]})
        assert result["ok"] is False
        assert result["code"] == "CREDENTIAL_SCOPE_MISMATCH"
