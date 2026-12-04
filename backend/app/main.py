"""非遗文化传承保护平台 后端服务入口。

启动：uvicorn app.main:app --host 127.0.0.1 --port 8000
健康检查：GET /api/health
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import settings
from app.fund_control import FundControlError
from app.routers import ROUTERS
from app.store import store


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """启动时幂等写入经费额度管控演示场景（失败不阻断服务）。"""
    try:
        from app.fund_control import fund_control

        fund_control.seed_demo_scenario()
    except Exception as exc:  # noqa: BLE001 - 演示数据失败不应影响主服务
        print(f"[startup] 经费管控演示场景初始化跳过：{exc}")
    yield


app = FastAPI(title="非遗文化传承保护平台", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/api/health")
def health() -> dict[str, object]:
    """健康检查：确认服务已经监听、示例数据已经就绪。"""
    return {"ok": True, "app": settings.app_name, "modules": len(store.module_names())}


@app.exception_handler(FundControlError)
async def fund_control_error_handler(_request: Request, exc: FundControlError) -> JSONResponse:
    """经费管控业务规则错误统一按平台 {ok,message} 契约返回（HTTP 200）。"""
    return JSONResponse(
        status_code=200,
        content={"ok": False, "message": str(exc), "code": exc.code, **(exc.details or {})},
    )


@app.get("/api/overview")
def overview() -> dict[str, object]:
    """运营概览：把各业务模块的待处理量汇总成看板卡片。"""
    return store.overview()


# 资源路由含 /api/{module}，必须放在 health / overview 之后注册，
# 否则固定路径会被动态路径抢先匹配。
for router in ROUTERS:
    app.include_router(router)
