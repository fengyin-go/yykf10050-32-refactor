"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。

风险评估交接路由包含 /api/risk_result 下的字面路径，必须先于
resource 的 ``/{module}/{entry_id}`` 动态路由注册，避免被当成条目 id。
"""
from __future__ import annotations

from app.routers import resource, risk_handover

ROUTERS = [risk_handover, resource]
