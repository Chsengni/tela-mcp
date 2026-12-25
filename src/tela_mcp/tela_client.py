"""tela HTTP API 客户端：封装 OpenAI 兼容端点，统一注入认证与错误处理。

不依赖 tela 的 C++ 代码，只走它的 HTTP server（tela serve）。
"""
from __future__ import annotations

import json
from typing import Any

import httpx

from .auth_core import upstream_auth_headers
from .config import Settings
from .util import decode_b64_image  # noqa: F401  —— 对外保留导入路径


class TelaAPIError(RuntimeError):
    """tela 返回的非 2xx 或连接失败。"""

    def __init__(self, status: int, message: str, payload: Any = None) -> None:
        super().__init__(f"tela HTTP {status}: {message}")
        self.status = status
        self.payload = payload


class TelaClient:
    """异步客户端。每次 tool 调用创建一个实例，无状态、可并发。"""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = httpx.AsyncClient(
            base_url=settings.tela_base_url,
            headers={"Accept": "application/json", **upstream_auth_headers(settings)},
            timeout=settings.timeout,
        )

    async def __aenter__(self) -> "TelaClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._client.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        raw: bool = False,
    ) -> Any:
        try:
            resp = await self._client.request(method, path, json=json_body, params=params)
        except httpx.ConnectError as e:
            raise TelaAPIError(
                0, f"无法连接 tela ({self._settings.tela_base_url})，请确认 tela serve 已启动"
            ) from e
        except httpx.TimeoutException as e:
            raise TelaAPIError(0, "请求 tela 超时，可调大 TELA_TIMEOUT") from e
        except httpx.HTTPError as e:
            raise TelaAPIError(0, str(e)) from e

        if resp.status_code >= 400:
            try:
                payload = resp.json()
            except Exception:
                payload = resp.text
            raise TelaAPIError(resp.status_code, _extract_message(payload), payload)

        if raw:
            # 统一小写 key，调用方 .get("content-type") 才不会因服务端大小写而落空
            return resp.content, {k.lower(): v for k, v in resp.headers.items()}
        try:
            return resp.json()
        except Exception:
            return {"text": resp.text}

    # ---- 同步端点 ----

    async def health(self) -> dict[str, Any]:
        """GET /health —— 免认证探活。"""
        return await self._request("GET", "/health")

    async def livez(self) -> dict[str, Any]:
        """GET /livez —— 进程存活探针。"""
        return await self._request("GET", "/livez")

    async def readyz(self) -> dict[str, Any]:
        """GET /readyz —— 服务就绪探针。"""
        return await self._request("GET", "/readyz")

    async def metrics(self) -> str:
        """GET /metrics —— Prometheus 文本指标。"""
        content, _ = await self._request("GET", "/metrics", raw=True)
        return content.decode("utf-8", "replace")

    async def list_models(self) -> Any:
        """GET /v1/models —— 列出已安装的 checkpoint。"""
        return await self._request("GET", "/v1/models")

    async def get_model(self, model_id: str) -> Any:
        """GET /v1/models/{id} —— 查看单个 checkpoint。"""
        from urllib.parse import quote

        return await self._request("GET", f"/v1/models/{quote(model_id, safe='')}")

    async def list_refmods(self) -> Any:
        """GET /v1/refmods —— 列出已安装的预编码 RefMod（tela 0.5.21+）。"""
        return await self._request("GET", "/v1/refmods")

    async def generate_image(self, payload: dict[str, Any]) -> Any:
        """POST /v1/images/generations —— 同步文生图。"""
        return await self._request("POST", "/v1/images/generations", json_body=payload)

    async def edit_image(self, payload: dict[str, Any]) -> Any:
        """POST /v1/images/edits —— 参考图编辑 / 局部重绘。"""
        return await self._request("POST", "/v1/images/edits", json_body=payload)

    async def image_content(self, image_id: str) -> tuple[bytes, dict[str, str]]:
        """GET /v1/images/{id}/content —— 下载 URL 格式图片产物。"""
        from urllib.parse import quote

        return await self._request("GET", f"/v1/images/{quote(image_id, safe='')}/content", raw=True)

    async def submit_video(self, payload: dict[str, Any]) -> Any:
        """POST /v1/videos —— 异步提交视频任务，返回 job id。"""
        return await self._request("POST", "/v1/videos", json_body=payload)

    async def remix_video(self, video_id: str, payload: dict[str, Any]) -> Any:
        """POST /v1/videos/{id}/remix —— 基于已完成视频任务进行 Remix（tela 0.5.22+）。"""
        from urllib.parse import quote

        return await self._request("POST", f"/v1/videos/{quote(video_id, safe='')}/remix", json_body=payload)

    async def list_videos(
        self,
        limit: int = 20,
        after: str | None = None,
        order: str = "desc",
    ) -> Any:
        """GET /v1/videos —— 列出视频任务（tela 0.5.19+）。"""
        params: dict[str, Any] = {"limit": limit, "order": order}
        if after:
            params["after"] = after
        return await self._request("GET", "/v1/videos", params=params)

    async def get_video(self, video_id: str) -> Any:
        """GET /v1/videos/{id} —— 轮询任务状态。"""
        from urllib.parse import quote

        return await self._request("GET", f"/v1/videos/{quote(video_id, safe='')}")

    async def video_content(self, video_id: str) -> tuple[bytes, dict[str, str]]:
        """GET /v1/videos/{id}/content —— 下载 mp4 原始字节。"""
        from urllib.parse import quote

        return await self._request("GET", f"/v1/videos/{quote(video_id, safe='')}/content", raw=True)

    async def video_preview(self, video_id: str) -> tuple[bytes, dict[str, str]]:
        """GET /v1/videos/{id}/preview —— 获取进行中视频任务的最新实时预览 PNG（tela 0.5.26+）。"""
        from urllib.parse import quote

        return await self._request("GET", f"/v1/videos/{quote(video_id, safe='')}/preview", raw=True)

    async def video_events(
        self,
        video_id: str,
        *,
        timeout: float = 30.0,
        max_events: int = 100,
    ) -> list[dict[str, Any]]:
        """GET /v1/videos/{id}/events —— 读取 SSE 进度事件，遇到 completed/failed 后结束。"""
        from urllib.parse import quote

        path = f"/v1/videos/{quote(video_id, safe='')}/events"
        events: list[dict[str, Any]] = []
        event_name: str | None = None
        data_lines: list[str] = []

        async with self._client.stream("GET", path, timeout=timeout) as resp:
            if resp.status_code >= 400:
                body = await resp.aread()
                try:
                    payload: Any = json.loads(body)
                except Exception:
                    payload = body.decode("utf-8", "replace")
                raise TelaAPIError(resp.status_code, _extract_message(payload), payload)

            async for raw_line in resp.aiter_lines():
                line = raw_line.rstrip("\r")
                if line.startswith("event:"):
                    event_name = line[6:].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[5:].strip())
                elif line == "":
                    if data_lines:
                        payload_text = "\n".join(data_lines)
                        try:
                            payload: Any = json.loads(payload_text) if payload_text else None
                        except json.JSONDecodeError:
                            payload = {"text": payload_text}
                        event = event_name or "message"
                        events.append({"event": event, "data": payload})
                        if event in {"completed", "failed"}:
                            break
                    event_name = None
                    data_lines = []

                if len(events) >= max_events:
                    break

        return events

    async def delete_video(self, video_id: str) -> Any:
        """DELETE /v1/videos/{id} —— 删除任务与临时文件。"""
        from urllib.parse import quote

        return await self._request("DELETE", f"/v1/videos/{quote(video_id, safe='')}")

    async def free(self) -> Any:
        """POST /free —— 卸载 VRAM，不停止服务。"""
        return await self._request("POST", "/free")


def _extract_message(payload: Any) -> str:
    """从 tela 的错误响应里抠出可读信息。"""
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("code") or payload)
        if err:
            return str(err)
    return str(payload)[:500]
