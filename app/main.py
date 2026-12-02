"""FastAPI 应用入口。

W1 的验收标准就是：`uvicorn app.main:app` 一条命令起服务，/health 返回 200。
"""

import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.action_routes import router as action_router
from app.api.asset_routes import public_router as public_asset_router
from app.api.asset_routes import router as asset_router
from app.api.feishu_routes import public_router as public_feishu_router
from app.api.feishu_routes import router as feishu_router
from app.api.chat_routes import router as chat_router
from app.api.agent_routes import router as agent_router
from app.api.kb_routes import router as kb_router
from app.api.cost_routes import router as cost_router
from app.api.event_routes import router as event_router
from app.api.capacity_routes import router as capacity_router
from app.api.inspection_routes import router as inspection_router
from app.api.p1_routes import router as p1_router
from app.api.system_routes import router as system_router
from app.api.notify_routes import router as notify_router
from app.api.alert_routes import router as alert_router
from app.api.recovery_routes import router as recovery_router
from app.api.routes import router
from app.api.team_routes import router as team_router
from app.config import get_settings
from app.llm_runtime import get_runtime
from app.logging import get_logger, setup_logging
from app.mcp_auth import MCPAuthMiddleware

logger = get_logger(__name__)
STARTED_AT = time.time()
STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_logging()
    logger.info(
        "service starting",
        extra={"span": f"{settings.app_name} v{settings.app_version} env={settings.env}"},
    )
    try:
        from app import action_ledger, workflow
        from team import TeamStatus
        from team.store import TicketStore

        unknown_actions = action_ledger.reconcile_on_startup()
        if unknown_actions:
            store = TicketStore(settings.tickets_dir)
            for item in unknown_actions:
                case = store.load(str(item.get("case_id") or ""))
                if case is None:
                    continue
                if case.status is TeamStatus.EXECUTING:
                    workflow.record(
                        case, TeamStatus.FAILED, actor="系统", action="reconcile",
                        detail="动作结果未知：中断前未保存回执，待人工对账",
                    )
                case.verification = {
                    **(case.verification or {}),
                    "action_attribution": "unknown",
                    "unknown_action_id": item.get("action_id"),
                }
                store.save(case)
            logger.warning("action ledger reconciled %d unknown actions", len(unknown_actions))
    except Exception as exc:  # noqa: BLE001 - 对账失败不能拖垮平台启动
        logger.error("action ledger reconciliation failed: %s", exc)
    worker = None
    inspection_scheduler = None
    business_probe_worker = None
    if get_runtime().key_configured():
        try:
            from app.api.team_routes import get_orchestrator
            from app.events import EventStore
            from app.worker import DiagnosisWorker

            worker = DiagnosisWorker(
                EventStore(settings.event_db_path), get_orchestrator,
                interval_s=settings.worker_interval_s,
                timeout_s=settings.autodiagnose_timeout_s,
                tickets_dir=settings.tickets_dir,
            )
            await worker.start()
            logger.info("auto diagnosis worker started")
        except Exception as exc:  # noqa: BLE001 - 自动诊断起不来不能拖垮平台
            logger.error("auto diagnosis worker failed to start: %s", exc)
    app.state.worker = worker
    if settings.inspection_enabled:
        try:
            from app.inspection import InspectionScheduler

            inspection_scheduler = InspectionScheduler(
                scope_path=settings.inspection_scope_path,
                db_path=settings.inspection_db_path,
                report_dir=settings.inspection_report_dir,
                daily_at=settings.inspection_daily_at,
                interval_s=settings.inspection_interval_s,
                timeout_s=settings.inspection_timeout_s,
                task_type=settings.inspection_task_type,
                include_capacity=settings.inspection_include_capacity,
            )
            await inspection_scheduler.start()
            logger.info("P0 inspection scheduler started")
        except Exception as exc:  # noqa: BLE001 - 巡检起不来不能拖垮平台
            logger.error("P0 inspection scheduler failed to start: %s", exc)
    app.state.inspection_scheduler = inspection_scheduler
    if settings.business_probe_enabled:
        try:
            from app.business_probe import load_business_probes
            from app.business_probe_worker import BusinessProbeWorker

            probes = load_business_probes(settings.business_probes_path)
            if probes:
                business_probe_worker = BusinessProbeWorker(
                    probes,
                    interval_s=settings.business_probe_interval_s,
                    fail_threshold=settings.business_probe_fail_threshold,
                    recover_threshold=settings.business_probe_recover_threshold,
                    state_path=settings.business_probe_state_path,
                )
                await business_probe_worker.start()
                logger.info("business probe worker started: %s", ",".join(sorted(probes)))
            else:
                logger.warning("business probe enabled but no probes loaded")
        except Exception as exc:  # noqa: BLE001 - 探针起不来不能拖垮平台
            logger.error("business probe worker failed to start: %s", exc)
    app.state.business_probe_worker = business_probe_worker
    try:
        # Mount 不会自动执行子应用的 lifespan；MCP 的 session manager 必须
        # 在主应用 lifespan 内显式启动，否则请求会报 Task group not initialized。
        mcp_app = getattr(app.state, "mcp_app", None)
        if mcp_app is not None:
            async with mcp_app.router.lifespan_context(mcp_app):
                yield
        else:
            yield
    finally:
        if worker is not None:
            await worker.stop()
        if inspection_scheduler is not None:
            await inspection_scheduler.stop()
        if business_probe_worker is not None:
            await business_probe_worker.stop()
        logger.info("service stopping")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="AIOps Agent Platform",
        version=settings.app_version,
        description="能自主诊断微服务故障、并且能证明自己诊断得对的运维智能体平台",
        lifespan=lifespan,
    )
    app.include_router(router)
    app.include_router(team_router)
    app.include_router(action_router)
    app.include_router(alert_router)
    app.include_router(recovery_router)
    app.include_router(public_asset_router)
    app.include_router(asset_router)
    app.include_router(public_feishu_router)
    app.include_router(feishu_router)
    app.include_router(chat_router)
    app.include_router(agent_router)
    app.include_router(kb_router)
    app.include_router(cost_router)
    app.include_router(event_router)
    app.include_router(capacity_router)
    app.include_router(inspection_router)
    app.include_router(p1_router)
    app.include_router(system_router)
    app.include_router(notify_router)

    # MCP Streamable HTTP：与主站同端口暴露 /mcp，供外部 Agent 发现和调用只读工具。
    try:
        from mcp_servers.aiops_tools import mcp as mcp_server

        mcp_app = mcp_server.streamable_http_app(
            streamable_http_path="/",
            stateless_http=True,
            host="0.0.0.0",
        )
        app.state.mcp_app = mcp_app
        app.mount("/mcp", MCPAuthMiddleware(mcp_app))
    except Exception as exc:  # pragma: no cover - 可选依赖/运行时保护
        logger.warning("MCP mount skipped: %s", exc)


    # HTML 页面一律不缓存：改动频繁，浏览器按 last-modified 做的启发式缓存
    # 会导致「改了但没生效」的假象（用户已经踩过一次）
    def _html(name: str) -> FileResponse:
        return FileResponse(
            STATIC_DIR / name,
            headers={"Cache-Control": "no-cache, no-store, must-revalidate", "Pragma": "no-cache"},
        )

    # 状态页由后端托管：部署到服务器后，打开一个网址就能看，不需要本地文件
    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    async def index() -> FileResponse:
        return _html("index.html")

    @app.api_route("/console", methods=["GET", "HEAD"], include_in_schema=False)
    async def console() -> FileResponse:
        return _html("console.html")

    @app.api_route("/team", methods=["GET", "HEAD"], include_in_schema=False)
    async def team() -> FileResponse:
        return _html("team.html")

    @app.api_route("/viewer", methods=["GET", "HEAD"], include_in_schema=False)
    async def viewer() -> FileResponse:
        return _html("viewer.html")

    @app.api_route("/trace", methods=["GET", "HEAD"], include_in_schema=False)
    async def trace() -> FileResponse:
        """统一轨迹回放：单岗 trace 与三岗 team_trace 同一页面。"""
        return _html("trace.html")

    @app.api_route("/alerts", methods=["GET", "HEAD"], include_in_schema=False)
    async def alerts_page() -> FileResponse:
        """告警中心：告警落地 → 选择是否唤起 agent 诊断。"""
        return _html("alerts.html")

    @app.api_route("/assets", methods=["GET", "HEAD"], include_in_schema=False)
    async def assets_page() -> FileResponse:
        """资产台账：主机/服务/标签一屏可见（W1 最小实现）。"""
        return _html("assets.html")

    @app.api_route("/workbench", methods=["GET", "HEAD"], include_in_schema=False)
    async def workbench() -> FileResponse:
        """工作台：浅色 app 屏，左侧导航 + 指标 + 告警流 / 工单队列 / 动作白名单。"""
        return _html("workbench.html")

    @app.api_route("/inspection", methods=["GET", "HEAD"], include_in_schema=False)
    async def inspection_page() -> FileResponse:
        """P0 巡检日报：只读查看覆盖率、异常、观测缺失和证据。"""
        return _html("inspection.html")

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    return app


app = create_app()
