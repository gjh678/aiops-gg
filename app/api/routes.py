"""HTTP 路由。

约定：
- 所有响应都是结构化 JSON，方便被评测脚本与前端消费；
- 任何花钱的入口（/diagnose）都必须先确认模型已配置，否则直接 503，不浪费一次调用。
"""

import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from agent import ReactAgent
from app.auth import require_access
from app import alerts as alert_store
from app.config import get_settings
from app.llm_runtime import get_runtime
from app.logging import get_logger
from app.overview import build_overview
from tools import build_default_registry
from team.store import TicketStore

router = APIRouter()
logger = get_logger(__name__)
_STARTED_AT = time.time()
_agent: ReactAgent | None = None


class HealthResponse(BaseModel):
    status: str
    app: str
    version: str
    env: str
    uptime_s: float
    llm_configured: bool
    llm_profile: str = ""
    llm_provider: str = ""
    llm_model: str = ""


class DiagnoseRequest(BaseModel):
    query: str = Field(min_length=1, max_length=4000, description="运维问题或告警描述")
    max_steps: int = Field(default=8, ge=1, le=30, description="ReAct 最大步数")
    budget_usd: float | None = Field(default=None, gt=0, description="预留：单次运行预算覆盖值")


def _get_agent() -> ReactAgent:
    global _agent
    runtime = get_runtime()
    if not runtime.key_configured():
        raise HTTPException(
            status_code=503,
            detail="未配置当前模型档位的 Key（LLM_API_KEY / QWEN_API_KEY / DEEPSEEK_API_KEY）：请在服务端设置后再试",
        )
    if _agent is None:
        _agent = ReactAgent(runtime.build_client(), build_default_registry())
    return _agent


def reset_agent() -> None:
    """模型切换后清掉旧 client，下一次 /diagnose 用新 profile。"""
    global _agent
    _agent = None


@router.get("/health", response_model=HealthResponse, tags=["ops"])
async def health() -> HealthResponse:
    settings = get_settings()
    runtime = get_runtime()
    return HealthResponse(
        status="ok",
        app=settings.app_name,
        version=settings.app_version,
        env=settings.env,
        uptime_s=round(time.time() - _STARTED_AT, 3),
        llm_configured=runtime.key_configured(),
        llm_profile=runtime.current_profile().id,
        llm_provider=runtime.current_profile().provider,
        llm_model=runtime.current_profile().model,
    )


@router.get("/version", tags=["ops"])
async def version() -> dict[str, Any]:
    settings = get_settings()
    runtime = get_runtime()
    profile = runtime.current_profile()
    return {
        "app": settings.app_name,
        "version": settings.app_version,
        "provider": profile.provider,
        "model": profile.model,
        "profile_id": profile.id,
    }


@router.get("/metrics", tags=["ops"], include_in_schema=False)
async def metrics() -> PlainTextResponse:
    """最小自监控指标；可直接被 Prometheus 抓取，不依赖额外客户端库。"""
    state = alert_store.stats()
    tickets = TicketStore(get_settings().tickets_dir).list_recent(1000)
    settings = get_settings()
    lines = [
        "# HELP aiops_uptime_seconds Process uptime in seconds.",
        "# TYPE aiops_uptime_seconds gauge",
        f"aiops_uptime_seconds {round(time.time() - _STARTED_AT, 3)}",
        "# HELP aiops_alerts Number of alerts by state.",
        "# TYPE aiops_alerts gauge",
    ]
    for key in ("open", "investigating", "resolved", "ignored", "silenced"):
        lines.append(f'aiops_alerts{{state="{key}"}} {int(state.get(key, 0))}')
    lines += [
        "# HELP aiops_tickets_recent Number of recent tickets available to the process.",
        "# TYPE aiops_tickets_recent gauge",
        f"aiops_tickets_recent {len(tickets)}",
        "# HELP aiops_llm_configured Whether the current LLM profile has a server-side key.",
        "# TYPE aiops_llm_configured gauge",
        f"aiops_llm_configured {1 if get_runtime().key_configured() else 0}",
        f'aiops_info{{version="{settings.app_version}",env="{settings.env}"}} 1',
    ]
    return PlainTextResponse("\n".join(lines) + "\n")


@router.get("/tools", tags=["agent"])
async def list_tools() -> dict[str, Any]:
    """把工具清单暴露出来，前端/调试用。注意：schema 不含任何凭证。"""
    registry = build_default_registry()
    return {"count": len(registry.names()), "tools": registry.describe()}


@router.get("/api/overview", tags=["ops"], dependencies=[Depends(require_access)])
async def overview() -> dict[str, Any]:
    """主机状态总览：CPU / 内存 / 磁盘 / 抓取目标 / 告警。

    所有指标做容错，Prometheus 不可用时返回 grade=unknown 而不是报错。
    """
    return await build_overview()


@router.post("/diagnose", tags=["agent"], dependencies=[Depends(require_access)])
async def diagnose(req: DiagnoseRequest) -> dict[str, Any]:
    agent = _get_agent()
    result = await agent.run(req.query, max_steps=req.max_steps)
    logger.info(
        "diagnose finished",
        extra={
            "run_id": result.run_id,
            "step": len(result.steps),
            "tokens": result.total_tokens,
            "cost_usd": round(result.total_cost_usd, 6),
            "span": result.status,
        },
    )
    return result.to_dict()


@router.get("/api/overview/history", dependencies=[Depends(require_access)])
async def overview_history(instance: str = "") -> dict:
    from app.overview import build_history
    if len(instance) > 256:
        raise HTTPException(status_code=422, detail="实例名称过长")
    return await build_history(instance)
