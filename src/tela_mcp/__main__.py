"""CLI 入口：tela-mcp [--transport stdio|streamable-http]

调用 tela 后端强制认证（API Key，Bearer 或 x-api-key 二选一）。
默认 stdio：无 HTTP 入站层；streamable-http：默认要求 Bearer 入站认证。
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from starlette.applications import Starlette

    from .config import Settings


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tela-mcp",
        description="把 tela serve 的 HTTP API 暴露为 MCP tools（后端认证强制）",
    )
    p.add_argument(
        "--transport",
        choices=("stdio", "streamable-http"),
        default=None,
        help="传输方式；默认读 MCP_TRANSPORT，缺省为 stdio",
    )
    p.add_argument("--host", default=None, help="HTTP 监听地址，默认 127.0.0.1")
    p.add_argument("--port", type=int, default=None, help="HTTP 监听端口，默认 8000")
    p.add_argument("--env-file", default=None, help="指定 .env 文件，默认当前目录 .env")
    return p


def build_http_app(settings: "Settings") -> "Starlette":
    """构造带可选 Bearer 中间件的 Streamable HTTP ASGI app。

    显式把内层 FastMCP 的 session manager lifespan 挂到外层 Starlette 上：
    当前 starlette 版本不再自动把 lifespan 透传给 Mount 的子 app，
    不这样做会导致 "Task group is not initialized" 500。
    """
    from contextlib import asynccontextmanager

    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.requests import Request
    from pathlib import Path
    from starlette.responses import FileResponse, JSONResponse
    from starlette.routing import Mount, Route

    from .auth import BearerAuthMiddleware
    from .server import mcp, settings as mcp_settings

    async def healthz(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    async def download_output(request: Request):
        filename = request.path_params.get("filename", "")
        if not filename or Path(filename).name != filename or filename in (".", ".."):
            return JSONResponse({"error": "invalid filename"}, status_code=400)
        out_dir = mcp_settings.output_dir.resolve()
        target = (out_dir / filename).resolve()
        if target.parent != out_dir or not target.is_file():
            return JSONResponse({"error": "file not found"}, status_code=404)
        return FileResponse(target, filename=filename)

    inner = mcp.streamable_http_app()

    @asynccontextmanager
    async def _lifespan(app: "Starlette"):
        async with mcp.session_manager.run():
            yield

    return Starlette(
        lifespan=_lifespan,
        routes=[
            Route("/healthz", healthz, methods=["GET"]),
            Route("/outputs/{filename:str}", download_output, methods=["GET", "HEAD"]),
            Mount("/", app=inner),
        ],
        middleware=[
            Middleware(
                BearerAuthMiddleware,
                tokens=settings.mcp_tokens,
                public_paths=settings.public_paths,
                enabled=settings.require_auth,
            )
        ],
    )


def main() -> None:
    args = _parser().parse_args()

    # 命令行覆盖环境变量，必须在 Settings.load() 之前
    if args.env_file is not None:
        os.environ["ENV_FILE"] = args.env_file
    if args.transport is not None:
        os.environ["MCP_TRANSPORT"] = args.transport
    if args.host is not None:
        os.environ["MCP_HOST"] = args.host
    if args.port is not None:
        os.environ["MCP_PORT"] = str(args.port)

    from .config import ConfigError, Settings

    try:
        settings = Settings.load()
    except ConfigError as e:
        print(f"配置错误: {e}", file=sys.stderr)
        sys.exit(2)

    from .server import mcp  # noqa: E402  —— 导入时才会构造 FastMCP 并注册 tools

    if settings.transport == "stdio":
        mcp.run(transport="stdio")
        return

    import uvicorn

    uvicorn.run(
        build_http_app(settings),
        host=settings.host,
        port=settings.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
