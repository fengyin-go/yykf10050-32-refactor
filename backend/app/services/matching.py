"""风险查阅与证据交接共用的匹配判断（S11 收拢点）。

规则边界（两处口径刻意分开，写法统一在本模块）：

1. ``query`` 检索口径 —— 列表查询与 CSV 导出共用，保持旧版 v1 行为不变：
   对每个筛选字段，把「去首尾空白后的模式」与「字段文本」都做
   ``casefold`` 后做**子串包含**判断，即
   ``pattern.casefold() in value.casefold()``；多个字段之间为 AND；
   ``keyword`` 只作用于服务的第一个 LIST_FIELD；``status`` 为精确等值；
   过滤保持仓库记录原顺序，分页在过滤之后切片，``total`` 为过滤后总数。
   「部分编号匹配」（例如用 ``007`` 同时命中 ``HT-A-007`` 与
   ``HT-B-007``）就是这条包含规则，不做分词、不做前缀特判。

2. ``identity`` 认领口径 —— 领用 / 接办 / 归属核对使用：
   记录身份以存储主键 ``id`` 为唯一凭据；条款编号只表达业务编号，
   同编号跨合同、同条款多个近似编号、筛选后补入同号风险都会让编号
   不唯一，因此认领绝不允许「按编号取第一条」。身份解析顺序为
   显式记录 id → 凭据快照中的选中 id → 精确条款编号 + 合同归属收窄；
   仍有多个候选时返回歧义，由调用方带着实际选中记录接续。

CSV 的公式前缀转义也收敛到本模块的 :func:`csv_safe_cell`，
与旧路由逐字一致：以 ``=`` ``+`` ``-`` ``@`` 开头的单元格前加单引号。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

#: 旧版查询口径的规则标识，写入筛选对照件，供证据核对。
MATCH_RULE_ID = "contains-casefold-v1"
MATCH_RULE_LABEL = "字段包含匹配（大小写不敏感），与列表/CSV 旧版查询口径一致"

#: 认领口径的规则标识。
IDENTITY_RULE_ID = "record-id-identity-v1"
IDENTITY_RULE_LABEL = (
    "领用凭据以风险评估记录 id 为唯一身份；条款编号仅用于筛选与归属核对，"
    "同编号/近似编号不参与认领目标的猜测"
)

#: CSV 保留的原有总量上限（导出一次性取全量的页大小）。
CSV_ROW_CAP = 1_000_000

#: 需要做公式注入转义的前缀（与旧版 resource 路由一致）。
CSV_FORMULA_PREFIXES = ("=", "+", "-", "@")

#: 统一的业务措辞，路由与服务共用，避免同一判断多种写法。
WORDING = {
    "rule_boundary": (
        "筛选走部分编号包含口径（{query_rule}）；领用走记录身份口径"
        "（{identity_rule}），两套判断共用本模块但边界互不混用。"
    ).format(query_rule=MATCH_RULE_ID, identity_rule=IDENTITY_RULE_ID),
    "credential_scope": "领取凭据只能指向清单当时选中的风险评估记录 id，不得改指同编号或后补记录。",
    "claimed": "已按领取凭据完成领用，归属以交接单号与记录 id 为准。",
    "superseded": "原选中风险已被更高的人工复核结论替代，凭据指向的旧结果不能继续接办。",
    "drift": "筛选结果相对旧清单快照发生变化（有补入/移除），凭据仍只指向原选中记录。",
    "ambiguous": "同一匹配解释下存在多条候选，无法仅凭编号确定实际选中记录。",
    "contract_mismatch": "风险记录的合同归属与发起接办的合同不一致，拒绝跨合同领取。",
}


def casefold_text(value: Any) -> str:
    """把任意字段值规整为可比较的小写文本（None 视为空串）。"""
    if value is None:
        return ""
    return str(value).casefold()


def contains_match(pattern: Any, target: Any) -> bool:
    """旧版字段筛选的唯一谓词：去空白模式在字段文本中做大小写不敏感包含。

    空模式视为不过滤（与路由层只传非空参数的行为一致）。
    """
    needle = str(pattern if pattern is not None else "").strip().casefold()
    if not needle:
        return True
    return needle in casefold_text(target)


def row_matches_filters(row: dict[str, Any], filters: dict[str, str] | None) -> bool:
    """逐字段应用旧版包含筛选；所有字段条件之间为 AND。"""
    for field_name, expected in (filters or {}).items():
        if not contains_match(expected, row.get(field_name, "")):
            return False
    return True


def apply_query(
    rows: Sequence[dict[str, Any]],
    *,
    filters: dict[str, str] | None = None,
    keyword: str | None = None,
    status: str | None = None,
    list_fields: Sequence[str] = (),
    keyword_field: str | None = None,
) -> list[dict[str, Any]]:
    """按旧版口径过滤并保持原顺序，返回新列表（不改动入参行）。

    过滤顺序与 ``BaseModuleService.list_entries`` 历史实现完全一致：
    字段筛选（AND）→ 首个 LIST_FIELD 上的 keyword 包含 → status 精确等值。
    """
    result = list(rows)
    result = [row for row in result if row_matches_filters(row, filters)]
    if keyword:
        field_name = keyword_field or (list_fields[0] if list_fields else None)
        if field_name:
            kw = keyword.strip()
            result = [row for row in result if contains_match(kw, row.get(field_name, ""))]
    if status:
        result = [row for row in result if row.get("status") == status]
    return result


def paginate(rows: Sequence[dict[str, Any]], page: int, size: int) -> list[dict[str, Any]]:
    """旧版分页切片：total 由调用方在切片前统计。"""
    start = (page - 1) * size
    return list(rows[start:start + size])


def csv_safe_cell(value: Any) -> str:
    """旧版 CSV 转义：公式前缀单元格前补单引号，其余原样转字符串。"""
    text = "" if value is None else str(value)
    if text.startswith(CSV_FORMULA_PREFIXES):
        return "'" + text
    return text


def canonical_json(payload: Any) -> str:
    """稳定的规范化 JSON，用于筛选指纹。"""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def filter_fingerprint(
    *,
    rule_id: str = MATCH_RULE_ID,
    inputs: dict[str, Any] | None = None,
    ordered_ids: Iterable[Any],
) -> str:
    """对「规则 + 筛选输入 + 实际取得的有序记录 id」取 sha256 指纹。"""
    digest = hashlib.sha256()
    digest.update(canonical_json(
        {"rule": rule_id, "inputs": inputs or {}, "ordered_ids": list(ordered_ids)}
    ).encode("utf-8"))
    return "sha256:" + digest.hexdigest()


@dataclass
class SelectionResolution:
    """身份解析结果：明确目标或歧义候选。"""

    target: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    reason: str = "resolved"

    @property
    def ok(self) -> bool:
        return self.target is not None


def exact_code_match(code: Any, row_code: Any) -> bool:
    """认领口径的条款编号边界：去空白后大小写不敏感的**精确等值**。

    与筛选口径的部分包含严格区分：``007`` 不会因为包含关系认领
    ``HT-B-007``；只有编号本身相等才视为同一条款身份。
    """
    left = str(code if code is not None else "").strip().casefold()
    right = str(row_code if row_code is not None else "").strip().casefold()
    return bool(left) and left == right


def resolve_identity(
    rows: Sequence[dict[str, Any]],
    *,
    risk_id: int | str | None = None,
    code: str | None = None,
    contract: str | None = None,
    contract_of: Any = None,
) -> SelectionResolution:
    """领用/接办时的记录身份解析。

    优先级：
    1. 显式 ``risk_id``（领取凭据里的记录 id）——直接定位，绝不被编号覆盖；
    2. 精确条款编号（:func:`exact_code_match`）+ 可选合同归属收窄；
    3. 唯一候选才返回；多个候选返回全部并标记歧义，禁止猜第一条。

    ``contract_of(row) -> str`` 由领域服务提供（风险行自带归属或
    经条款模块关联合同核对）。
    """
    if risk_id is not None and str(risk_id).strip() != "":
        try:
            wanted = int(risk_id)
        except (TypeError, ValueError):
            wanted = risk_id
        target = next((row for row in rows if row.get("id") == wanted), None)
        if target is None and not isinstance(wanted, int):
            target = next((row for row in rows if str(row.get("id")) == str(wanted)), None)
        if target is not None:
            return SelectionResolution(target=target, reason="credential-id")
        return SelectionResolution(target=None, candidates=[], reason="id-not-found")

    if code is not None and str(code).strip():
        same_code = [row for row in rows if exact_code_match(code, row.get("条款编号", ""))]
        if contract and contract_of is not None:
            narrowed = [
                row for row in same_code
                if str(contract_of(row) or "").strip() == str(contract).strip()
            ]
            if narrowed:
                same_code = narrowed
        if len(same_code) == 1:
            return SelectionResolution(target=same_code[0], reason="exact-code+contract")
        if len(same_code) > 1:
            return SelectionResolution(target=None, candidates=same_code, reason="ambiguous-code")
        return SelectionResolution(target=None, candidates=[], reason="code-not-found")

    return SelectionResolution(target=None, candidates=list(rows), reason="no-identity")


def public_evidence_row(row: dict[str, Any], fields: Sequence[str]) -> dict[str, Any]:
    """对照件里的评估行：保留身份与核对所需字段的快照。"""
    item = {"id": row.get("id"), "status": row.get("status")}
    for field_name in fields:
        item[field_name] = row.get(field_name, "")
    # 合同归属等额外字段（登记时带入或条款抽取补写）也要能在对照件里辨认。
    for extra in ("关联合同", "合同", "合同编号", "领用单号", "领用人"):
        if extra in row and extra not in item:
            item[extra] = row.get(extra)
    return item
