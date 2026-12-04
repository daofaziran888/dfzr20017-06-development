"""业务路由汇总：统一资源路由、跨模块业务路由与经费管控路由。"""
from __future__ import annotations

from app.routers import resource, business
from app.routers.fund_control import router as fund_control_router
from app.routers.fund_control import funding_link_router, funding_api_router

# 经费管控路由包含 /api/fund-control/* 与 /api/funding/... 深路径，
# 先于通用资源路由注册，避免动态段匹配歧义。
ROUTERS = [
    fund_control_router,
    funding_link_router,
    funding_api_router,
    business.router,
    resource.router,
]
