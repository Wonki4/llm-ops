"""FastAPI application entry point for LLM Ops Backend."""

import logging
import traceback
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, nullcontext

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import (
    access_groups,
    admin_teams,
    admin_usage,
    admin_users,
    announcements,
    auth,
    benchmarks,
    budgets,
    default_access_group,
    deployment_registration,
    external,
    gpu_profiles,
    input_rules,
    k8s_clusters,
    keys,
    llmd,
    llmd_releases,
    me,
    model_board,
    model_budgets,
    model_capacity,
    model_connections,
    model_demand,
    model_deployments,
    model_rate_limits,
    models_catalog,
    personal_budget_requests,
    portal_settings,
    recipe_validations,
    serving_access,
    serving_overview,
    serving_recipes,
    storages,
    subject_limits,
    team_requests,
    teams,
)
from app.config import settings
from app.mcp.server import install_mcp, validate_mcp_settings

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # Startup
    async with mcp_server.session_manager.run() if mcp_server else nullcontext():
        yield
    # Shutdown


app = FastAPI(
    title="LLM Ops Backend",
    description="Custom backend for LiteLLM team & model management",
    version="0.1.0",
    lifespan=lifespan,
)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register routers
app.include_router(auth.router)
app.include_router(me.router)
app.include_router(admin_teams.router)
app.include_router(teams.router)
app.include_router(keys.router)
app.include_router(team_requests.router)
app.include_router(personal_budget_requests.router)
app.include_router(models_catalog.router)
app.include_router(model_connections.router)
app.include_router(model_demand.router)
app.include_router(model_rate_limits.router)
app.include_router(model_budgets.router)
app.include_router(model_capacity.router)
app.include_router(input_rules.router)
app.include_router(subject_limits.router)
app.include_router(budgets.router)
app.include_router(portal_settings.router)
app.include_router(external.router)
app.include_router(admin_users.router)
app.include_router(access_groups.router)
app.include_router(default_access_group.router)
app.include_router(admin_usage.router)
app.include_router(announcements.router)
app.include_router(model_deployments.router)
app.include_router(deployment_registration.router)
app.include_router(recipe_validations.router)
app.include_router(benchmarks.router)
app.include_router(k8s_clusters.router)
app.include_router(llmd.router)
app.include_router(llmd_releases.router)
app.include_router(serving_recipes.router)
app.include_router(gpu_profiles.router)
app.include_router(storages.router)
app.include_router(serving_overview.router)
app.include_router(model_board.router)
app.include_router(serving_access.router)

# Portal admin MCP for super users (Claude Code, Keycloak OAuth); off unless APP_MCP_ENABLED.
# Validated even when off: the REST API rejects tokens issued to mcp_client_id regardless.
validate_mcp_settings(settings)
mcp_server = install_mcp(app) if settings.mcp_enabled else None


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Catch unhandled exceptions, log full traceback as ERROR, return 500."""
    logger.error(
        "Unhandled exception on %s %s\n%s",
        request.method,
        request.url.path,
        traceback.format_exc(),
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal Server Error"},
    )


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}
