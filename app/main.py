"""FastAPI application entrypoint combining Twiggy Commerce API, /mcp Streamable HTTP, and Genie Web UI."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import auth, commerce
from app.config import BASE_DIR
from app.db import ensure_initialized
from app.mcp_server import create_mcp_asgi_app, current_mcp_user, mcp_server
from app.routes import router as api_router

STATIC_DIR = BASE_DIR / "static"


async def _order_simulator_loop() -> None:
    while True:
        try:
            commerce.tick_all_active_orders()
        except Exception:
            pass
        await asyncio.sleep(3.0)


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_initialized()
    sim_task: asyncio.Task[None] | None = None
    if not os.getenv("VERCEL"):
        sim_task = asyncio.create_task(_order_simulator_loop())
    async with mcp_server.session_manager.run():
        try:
            yield
        finally:
            if sim_task:
                sim_task.cancel()
                try:
                    await sim_task
                except asyncio.CancelledError:
                    pass


app = FastAPI(
    title="Twiggy & Genie AI Food Ordering Platform",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


_MCP_FALLBACK_TASK: asyncio.Task[None] | None = None
_MCP_START_LOCK = asyncio.Lock()


async def _ensure_mcp_session_manager() -> None:
    """Guarantee MCP session manager is running even on serverless adapters that skip ASGI lifespan."""
    global _MCP_FALLBACK_TASK
    if getattr(mcp_server.session_manager, "_task_group", None) is not None:
        return
    async with _MCP_START_LOCK:
        if getattr(mcp_server.session_manager, "_task_group", None) is not None:
            return
        ready = asyncio.Event()

        async def _runner() -> None:
            async with mcp_server.session_manager.run():
                ready.set()
                await asyncio.Future()

        _MCP_FALLBACK_TASK = asyncio.create_task(_runner())
        await ready.wait()


@app.middleware("http")
async def mcp_bearer_auth_middleware(request: Request, call_next):
    ensure_initialized()
    path = request.url.path
    if path == "/mcp" or path.startswith("/mcp/"):
        await _ensure_mcp_session_manager()
        token = auth.extract_bearer_token(request.headers.get("authorization"))
        user = auth.verify_bearer_token(token)
        if not user:
            return JSONResponse(
                status_code=401,
                content={
                    "error": "Unauthorized",
                    "message": "Valid Authorization: Bearer <token> header required for /mcp.",
                },
                headers={"WWW-Authenticate": "Bearer"},
            )
        ctx_tok = current_mcp_user.set(user)
        try:
            return await call_next(request)
        finally:
            current_mcp_user.reset(ctx_tok)
    return await call_next(request)


app.include_router(api_router)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_home():
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return {"ok": True, "message": "Twiggy API & /mcp running."}


@app.get("/group/{code}")
def serve_group_page(code: str):
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return {"ok": True, "group_code": code}


# Mount official MCP Streamable HTTP Starlette app at root so /mcp answers directly without 307 redirects
app.mount("/", create_mcp_asgi_app())
