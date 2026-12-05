# 合同审查台

本地NLP模型根据合同条款段落判断风险级别与缺失条款，展示判断依据并将模糊条款交给人工复核。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 合同登记 | `contract` | 合同 | 合同编号、合同名称、签约主体 |
| 条款抽取 | `clause` | 条款 | 条款编号、条款内容、条款分类 |
| 风险模型 | `risk_model` | 风险模型 | 模型版本、训练样本、准确率值 |
| 风险评估 | `risk_result` | 风险评估 | 评估编号、条款编号、风险等级 |
| 人工复核 | `review` | 人工复核 | 复核编号、原评估结果、复核意见 |
| 条款模板 | `template` | 条款模板 | 模板名称、条款分类、标准表述 |
| 缺失条款 | `gap` | 缺失条款 | 合同编号、缺失类型、影响程度 |
| 签约主体 | `party` | 签约主体 | 主体名称、信用等级、历史纠纷 |
| 期限管理 | `deadline` | 期限 | 期限编号、起算日期、截止日期 |
| 修订记录 | `amendment` | 修订记录 | 修订编号、修订内容、修订原因 |
| 关键词库 | `keyword` | 关键词 | 关键词、风险权重、匹配模式 |
| 训练样本 | `train_data` | 训练样本 | 样本编号、条款原文、标注结果 |
| 版本比对 | `compare` | 版本比对 | 比对编号、源版本号、目标版本 |
| 法规库 | `statute` | 法规 | 法规编号、法规名称、发布单位 |
| 纠错反馈 | `feedback` | 纠错 | 纠错编号、原预测项、正确结果 |
| 义务矩阵 | `obligation` | 义务矩阵 | 义务编号、责任主体、义务内容 |
| 违约金条款 | `penalty` | 违约金 | 条款编号、触发条件、计算方式 |
| 历史合同 | `history` | 历史合同 | 合同编号、合同摘要、履行状态 |
| 批量审核 | `batch` | 批量审核 | 批次编号、合同数量、审核进度 |
| 审核报告 | `report` | 审核报告 | 报告编号、合同编号、风险汇总 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 风险评估查阅与证据交接（S11）

查询页、CSV 导出与条款抽取的领用/接办共用 `backend/app/services/matching.py`
这一份匹配判断，规则边界显式分为两层，写法统一在该模块的 `WORDING` 与规则常量里：

1. **检索口径 `contains-casefold-v1`（旧版不变）**：列表 `GET /api/{module}`
   与 CSV `GET /api/{module}/export` 对每个筛选字段执行
   `去空白模式.casefold() in 字段文本.casefold()` 的子串包含；多字段 AND，
   `keyword` 只作用于首个 `LIST_FIELDS`，`status` 精确等值；过滤后保持仓库原顺序，
   分页仍按原 `total` 与 `page/size` 切片；CSV 仍取全量上限 `1_000_000`、
   UTF-8 BOM、`\n` 行终止，并对 `= + - @` 前缀单元格补单引号转义。
   「部分编号匹配」（如 `007` 同时命中 `HT-A-2026-007` 与 `HT-B-2026-007`）
   就是这条包含规则。
2. **认领口径 `record-id-identity-v1`**：领用/接办只认风险评估记录主键 `id`
   （领取凭据 `credential_id` 指向的原选中记录）；条款编号仅用于筛选与归属核对，
   认领回退时使用**精确编号等值 + 合同归属**收窄，绝不按部分编号「取第一条」，
   因此同编号跨合同（合同 A/B）、近似编号、领用前补入同号高风险都不会领错记录。

风险评估新增的交接接口（`app/routers/risk_handover.py`，均为同一套服务判断）：

| 接口 | 作用 |
| --- | --- |
| `GET /api/risk_result/filter-evidence`（别名 `/evidence`、`/filter_evidence`、`/filter-comparison`、`/筛选对照件`） | 风险筛选对照件：回显 CSV 使用的输入、规则、指纹、`ordered_ids` 与实际取得的评估快照，持久化在 `risk_evidence` |
| `POST /api/risk_result/credentials` | 为旧清单中选中的风险签发只指向其 `id` 的领取凭据（`risk_credential`） |
| `POST /api/risk_result/claims`（别名 `/claim`、`/领用`） | 按凭据/清单行 id 领用；返回回执单号 `HO-xxxx`、目标记录与筛选漂移说明；失败留痕 |
| `POST /api/risk_result/continue`（别名 `/resume`、`/continue-selection`、`/接续`） | 原选择被更高人工结论替代或撤回导致接办失败后，按同一匹配解释从当前实际选中的风险接续办理 |
| `GET /api/risk_result/handover`、`/claims`、`/ownership[/{risk_id}]` | 交接明细与每条风险的当前有效归属（`risk_handover`，sqlite 持久化、重启可查） |
| `POST /api/clause/{clause_id}/handover`（`/risk-handover`、`/takeover`） | 条款抽取携带合同上下文发起领用，沿用同一匹配解释与记录身份，跨合同归属不一致直接拒绝 |
| `POST /api/clause/{clause_id}/continue` | 条款抽取侧的失效接续 |
| `POST /api/risk_result/handover/{id}/complete` | 交接完成标记 |

通用动作入口 `POST /api/{module}/{id}/actions` 也识别
`领用选中风险 / 领用风险 / 发起接办 / 接办 / 接续办理` 等动作词：
风险评估行以路径 `id` 为领取身份，条款行以路径 `id` 为合同上下文；
业务失败仍返回 HTTP 200 与 `{ ok: false, code, message }`，富结论放在 `entry` 中。

人工复核（`review`）记录只要填写了 `最终结论` 且其 `原评估结果` 指向某条风险的
评估编号或 `risk:<id>` 身份令牌，即视为更高人工结论替代：对该风险的凭据领用会返回
`SELECTION_SUPERSEDED` 并给出 `continue` 入口；`已撤回` 风险返回
`SELECTION_WITHDRAWN`。仓库回归见 `backend/tests/test_s11_handover.py`。
