"""MCP Server：把 tela serve 的 HTTP API 暴露成 MCP tools。

传输方式：
- stdio（默认）：本地客户端直连，无 HTTP、无 token
- streamable-http：远程客户端，可配 Bearer 入站认证

两种模式下 tools 完全一致。
"""
from __future__ import annotations

import os
import uuid
from typing import Any

from pathlib import Path

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from .auth_core import sign_download_path
from .config import Settings
from .tela_client import TelaAPIError, TelaClient
from .util import compact, decode_b64_image, image_value, media_payload

settings = Settings.load()

# DNS rebinding protection: off by default (inbound Bearer token already required).
# To restrict Host/Origin, set MCP_ALLOWED_HOSTS / MCP_ALLOWED_ORIGINS (comma separated).
_allowed_hosts = [h.strip() for h in os.getenv("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
_allowed_origins = [o.strip() for o in os.getenv("MCP_ALLOWED_ORIGINS", "").split(",") if o.strip()]
_security = (
    TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=_allowed_hosts,
        allowed_origins=_allowed_origins,
    )
    if (_allowed_hosts or _allowed_origins)
    else TransportSecuritySettings(enable_dns_rebinding_protection=False)
)

mcp = FastMCP(
    "tela-mcp",
    transport_security=_security,
    instructions=(
        "通过 tela serve 的 HTTP API 生成图像与视频。"
        "调用后端强制认证：必须在服务端配置 API Key（Bearer 或 x-api-key），匿名请求会被拒绝。"
    ),
)


def _save_bytes(data: bytes, prefix: str, ext: str) -> str:
    """把二进制结果落到 TELA_OUTPUT_DIR，返回绝对路径。"""
    settings.output_dir.mkdir(parents=True, exist_ok=True)
    name = f"{prefix}-{uuid.uuid4().hex[:10]}{ext}"
    path = settings.output_dir / name
    path.write_bytes(data)
    return str(path)


def _error(e: Exception) -> dict[str, Any]:
    """统一错误结构，避免异常裸奔到 MCP 客户端。"""
    if isinstance(e, TelaAPIError):
        return {"ok": False, "error": str(e), "status": e.status}
    return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def _compact(payload: dict[str, Any], **values: Any) -> dict[str, Any]:
    """只塞入非 None 字段，避免把 null 传给 tela 触发参数校验失败。"""
    return compact(payload, **values)


def _image_value(item: Any) -> Any:
    """从 OpenAI 格式的 data item 里取 b64_json，缺失则回退 url。"""
    return image_value(item)


@mcp.tool()
async def tela_health() -> dict[str, Any]:
    """探活：返回 tela serve 状态、GPU 与显存信息（免认证）。"""
    try:
        async with TelaClient(settings) as c:
            return {"ok": True, "health": await c.health()}
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_config_info() -> dict[str, Any]:
    """查看当前 MCP 配置摘要（密钥脱敏），用于排查认证问题。"""
    key = settings.tela_api_key
    masked = f"{key[:4]}...{key[-4:]}" if len(key) > 8 else ("***" if key else "")
    return {
        "ok": True,
        "tela_base_url": settings.tela_base_url,
        "upstream_auth": settings.tela_api_key_header,  # 强制认证，必为 bearer / x-api-key
        "upstream_key": masked,
        "inbound_auth": "bearer" if settings.require_auth else "none",
        "inbound_token_count": len(settings.mcp_tokens),
        "transport": settings.transport,
        "output_dir": str(settings.output_dir),
    }


@mcp.tool()
async def tela_list_models() -> dict[str, Any]:
    """列出 tela 已安装的 checkpoint（模型名可用于其它工具的 model 参数）。"""
    try:
        async with TelaClient(settings) as c:
            return {"ok": True, "models": await c.list_models()}
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_get_model(model_id: str) -> dict[str, Any]:
    """查看单个 checkpoint 详情。model_id 来自 tela_list_models。"""
    try:
        async with TelaClient(settings) as c:
            return {"ok": True, "model": await c.get_model(model_id)}
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_generate_image(
    prompt: str,
    size: str = "1216x1664",
    seed: int = -1,
    model: str | None = None,
    prompt_neg: str | None = None,
    controlnet: str | None = None,
    control: str | None = None,
    upscaler: str | None = None,
    output_format: str = "png",
    save_to_disk: bool = True,
    options: list[str] | None = None,
) -> dict[str, Any]:
    """文生图（同步）。

    Args:
        prompt: 提示词。
        size: 分辨率 "WxH" 或 "0.92mp" 这类像素量写法。
        seed: 随机种子，-1 表示随机。
        model: checkpoint 名，如 "minimax-h3-image-int4.safetensors"；省略用服务端启动默认值。
               可用 tela_list_models 查可用名。量化版本靠文件名后缀选：
               -int4.safetensors(INT4/W4A8，通用)、-nvfp4.safetensors(仅 RTX50)、
               _int8.safetensors(INT8)、_bf16.safetensors。精度默认自动推断，不用手动指定。
               切换 model 建议启动时不要固定 --sampler/--knots。
        prompt_neg: 负面提示词（tela 0.5.20+ 顶层字段 prompt-neg）。
        controlnet: ControlNet checkpoint 裸名（如 "xxx_controlnet_pruned_int8.safetensors:1.0"），
                    需配合 control 使用；仅支持 ControlNet 的模型可用。只填文件名，不要路径。
        control: 结构控制素材（深度图 / 姿态骨架 / Canny 边缘），支持本机路径自动上传。
        upscaler: latent upscaler checkpoint 裸名（SelfLift / 2+1、3+1 两阶段），只填文件名。
        output_format: png / jpeg / webp。
        save_to_disk: 默认把结果保存到本地并返回文件路径；False 则直接返回 base64。
        options: 额外参数，形如 ["denoise=0.8", "refmod=..."]。
                 注意：不能传 lora / quant / vram-budget / ram-budget / spill-dir / device / preset /
                 text-encoder / tokenizer 等，这些是 tela 的 HttpPolicy::deny，只能服务端启动时设置。
                 LoRA 请用 --lora 重启服务。

    生图配置（来自 tela 官方 minimax-h3 指南）：
        MiniMax-H3-Image (still)  6 steps  euler  cfg 1.0  —— 全部由 checkpoint 自动推断
        官方要求 omit --steps / --sampler / --shift，不要手动指定。

    注意：图像接口没有顶层 steps/sampler 字段，采样配置通过 model/checkpoint 自动推断，
    不要试图在 options 里塞 steps=xxx（tela 不认）。视频请用 tela_submit_video 的 steps/sampler 参数。
    """
    if output_format not in ("png", "jpeg", "webp"):
        return _error(ValueError("output_format 只能是 png / jpeg / webp"))
    body = _compact(
        {
            "prompt": prompt,
            "size": size,
            "response_format": "b64_json",
            "output_format": output_format,
        },
        seed=seed if seed != -1 else None,
        model=model,
        prompt_neg=prompt_neg,
        controlnet=controlnet,
        control=media_payload(control) if control else None,
        upscaler=upscaler,
        options=options,
    )
    try:
        async with TelaClient(settings) as c:
            result = await c.generate_image(body)
        if not save_to_disk:
            return {"ok": True, "result": result}

        saved: list[dict[str, Any]] = []
        items = result.get("data", []) if isinstance(result, dict) else []
        for item in items if isinstance(items, list) else []:
            value = _image_value(item)
            data = decode_b64_image(value) if isinstance(value, str) else None
            if data is not None:
                saved.append(
                    {
                        "path": _save_bytes(data, "image", f".{output_format}"),
                        "bytes": len(data),
                    }
                )
            else:
                saved.append({"remote_url": value})  # response_format=url 时的兜底
        return {"ok": True, "saved": saved, "count": len(saved)}
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_edit_image(
    prompt: str,
    images: list[str],
    mask: str | None = None,
    size: str = "1216x1664",
    seed: int = -1,
    model: str | None = None,
    prompt_neg: str | None = None,
    save_to_disk: bool = True,
    options: list[str] | None = None,
) -> dict[str, Any]:
    """参考图编辑 / 局部重绘（同步）。

    Args:
        prompt: 编辑描述。
        images: 参考图。支持三种：本机文件路径（MCP 自动读取并上传）、base64、data URI。
                多张即多参考。路径可带 :0.92mp / :w768 等修饰后缀。
        mask: 遮罩图，同样支持本机路径/base64/data URI；给出后自动走局部重绘。
              带修饰的写法（canvas=/mask=...:feather=12）放 options 里。
        size: 输出分辨率。
        seed: 随机种子，-1 表示随机。
        model: checkpoint 名，可用 tela_list_models 查看。
        prompt_neg: 负面提示词（tela 0.5.20+ 顶层字段 prompt-neg）。
        save_to_disk: 默认落盘返回路径。
        options: 额外参数，如 ["denoise=0.8"]。
                 不能传 lora / quant / device / preset 等 HttpPolicy::deny 参数（只能服务端启动设）。
    """
    if not images:
        return _error(ValueError("images 不能为空"))
    body = _compact(
        {
            "prompt": prompt,
            "images": [media_payload(i) for i in images],  # 本机文件 → data URI，实现真正上传
            "size": size,
            "response_format": "b64_json",
        },
        mask=media_payload(mask) if mask else None,
        seed=seed if seed != -1 else None,
        model=model,
        prompt_neg=prompt_neg,
        options=options,
    )
    try:
        async with TelaClient(settings) as c:
            result = await c.edit_image(body)
        if not save_to_disk:
            return {"ok": True, "result": result}

        saved: list[dict[str, Any]] = []
        items = result.get("data", []) if isinstance(result, dict) else []
        for item in items if isinstance(items, list) else []:
            value = _image_value(item)
            data = decode_b64_image(value) if isinstance(value, str) else None
            if data is not None:
                saved.append({"path": _save_bytes(data, "edit", ".png"), "bytes": len(data)})
            else:
                saved.append({"remote_url": value})
        return {"ok": True, "saved": saved, "count": len(saved)}
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_submit_video(
    prompt: str,
    refs: list[str] | None = None,
    frames: int | None = None,
    size: str | None = None,
    seed: int = -1,
    audio: str | None = None,
    steps: int | None = None,
    cfg: float | None = None,
    options: list[str] | None = None,
    model: str | None = None,
    sampler: str | None = None,
    prompt_neg: str | None = None,
    crf: int | None = None,
    pix_fmt: str | None = None,
    window_frames: int | None = None,
    first_frame: str | None = None,
    last_frame: str | None = None,
    remake: str | None = None,
    dial: str | None = None,
    controlnet: str | None = None,
    control: str | None = None,
    upscaler: str | None = None,
) -> dict[str, Any]:
    """提交异步视频任务，返回 job id，随后用 tela_list_videos / tela_get_video 轮询。

    Args:
        prompt: 提示词。
        refs: 参考素材（图片/视频/音频都放这里），支持本机路径（自动上传）/ base64 / data URI，
              可带 :0.92mp / :w768 等修饰；多个视频时 audio 自动默认 generate。
        frames: 帧数。
        size: 分辨率 "WxH" 或 "0.92mp"。
        seed: 随机种子，-1 表示随机。
        audio: forced / generate / none，或 forced:0-5s 这类区间写法。
        steps: 采样步数。必须与模型/distiller 配套（见下方 STEPS 对照表）；不填用服务端默认。
        cfg: CFG 值，蒸馏模型通常 1.0。
        sampler: 采样器，必须与模型配套（见下方 STEPS 对照表）。
                 可选 lcm / euler / piflow / res_2s / dpmpp_2m 等；不填用服务端默认。
        prompt_neg: 负面提示词（tela 0.5.20+ 顶层字段 prompt-neg）。
        crf: MP4 质量 0..51，越小越好（如 18）。
        pix_fmt: yuv420p（默认）或 yuv444p。
        window_frames: 窗口化生成的窗口帧数；0 表示单遍（关闭窗口）。
        first_frame / last_frame: 首帧 / 尾帧素材（本机路径自动上传）。
        remake: remake 视频素材（本机路径自动上传）。
        dial: steering vector checkpoint 裸名（tela 0.5.20+，只填文件名）。
        controlnet: ControlNet checkpoint 裸名（如 "xxx_pruned_int8.safetensors:1.0"），需配合 control。
        control: 结构控制素材（深度/姿态/Canny），本机路径自动上传。
        upscaler: latent upscaler checkpoint 裸名（SelfLift，只填文件名）。
        options: 额外参数，形如 ["spark=on", "step-cache=on"]。不要传 lora/quant/vram-budget/
                 ram-budget/spill-dir/device/preset/text-encoder 等——这些是 HttpPolicy::deny，
                 只能服务端启动设；LoRA 请用 --lora、quant 覆盖请重启 tela serve 加 --quant。
        model: checkpoint 名（视频模型），省略用启动默认值。
               量化版本靠模型名后缀选：xxx-int4.safetensors(INT4/W4A8，通用)、
               xxx-nvfp4.safetensors(仅 RTX50)、xxx_int8.safetensors(INT8)、xxx_bf16.safetensors。
               DiT/text/attn 精度默认自动推断，不用手动指定；要覆盖只能服务端启动加 --quant。

    STEPS / SAMPLER 对照表（来自 tela 官方 minimax-h3 指南，按模型/distiller 配套）：
        模型 / Distiller          steps   sampler   cfg
        AnyFlow 2.0 Ref2VA/T2VA    4       euler     1.0
        Pika H3 Flex (Ref2VA)      6       lcm       1.0
        LightX2V Turbo (FL2VA)     8       euler     1.0
        FastH3 Omni                8       euler     1.0
        pi-H3 1.5                  4       piflow    1.0
        Viggle Remake Swap/Edit    6       euler     1.0
        Base MiniMax-H3 (未蒸馏)   25-32   euler     1.0 (快) 或 4.5-5.0 (2x DiT + neg prompt)

    注意：tela 不支持逐请求切换 LoRA（options 里的 lora= 会返回 400）。要在别的 LoRA 下渲染，
    需重启 tela serve 加 --lora。拿不准 steps/sampler 时——不要传，让服务端按 checkpoint 自动推断，通常最稳。
    """
    body = _compact(
        {"prompt": prompt},
        refs=[media_payload(r) for r in refs] if refs else None,
        frames=frames,
        size=size,
        seed=seed if seed != -1 else None,
        audio=audio,
        steps=steps,
        cfg=cfg,
        sampler=sampler,
        model=model,
        prompt_neg=prompt_neg,
        crf=crf,
        pix_fmt=pix_fmt,
        window_frames=window_frames,
        first_frame=media_payload(first_frame) if first_frame else None,
        last_frame=media_payload(last_frame) if last_frame else None,
        remake=media_payload(remake) if remake else None,
        dial=dial,
        controlnet=controlnet,
        control=media_payload(control) if control else None,
        upscaler=upscaler,
        options=options,
    )
    try:
        async with TelaClient(settings) as c:
            job = await c.submit_video(body)
        return {"ok": True, "job": job, "hint": "用 tela_get_video(video_id=...) 轮询状态"}
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_list_videos(
    limit: int = 20,
    after: str | None = None,
    order: str = "desc",
) -> dict[str, Any]:
    """列出视频任务（tela 0.5.19+）。用于找 video_id、批量查看任务状态。

    Args:
        limit: 返回条数 1..100，默认 20。
        after: 分页游标，填上一个任务 id 后返回它之后的记录。
        order: desc（默认，最新在前）或 asc。

    返回 object=list、data 数组，以及 first_id / last_id / has_more 供翻页。
    status: queued | in_progress | completed | failed。
    """
    if not 1 <= limit <= 100:
        return _error(ValueError("limit 必须在 1..100"))
    if order not in ("asc", "desc"):
        return _error(ValueError("order 只能是 asc 或 desc"))
    try:
        async with TelaClient(settings) as c:
            return {"ok": True, "videos": await c.list_videos(limit, after, order)}
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_get_video(video_id: str) -> dict[str, Any]:
    """轮询视频任务状态。status: queued | in_progress | completed | failed。"""
    try:
        async with TelaClient(settings) as c:
            return {"ok": True, "job": await c.get_video(video_id)}
    except Exception as e:
        return _error(e)


def _build_download_url(filename: str, ctx: Context | None) -> dict[str, Any]:
    """生成可供客户端直接下载的 HTTP URL（带短期签名，也支持 Bearer 访问）。"""
    base_url = os.getenv("MCP_PUBLIC_URL", "").strip().rstrip("/")
    if not base_url and ctx is not None:
        try:
            req = ctx.request_context.request
        except Exception:
            req = None
        if req is not None:
            host = (req.headers.get("x-forwarded-host") or req.headers.get("host") or "").split(",")[0].strip()
            proto = (
                req.headers.get("x-forwarded-proto")
                or ("https" if (req.headers.get("cf-ray") or req.headers.get("cf-connecting-ip")) else req.url.scheme)
            ).split(",")[0].strip()
            if host:
                base_url = f"{proto}://{host}"

    raw_path = f"/outputs/{filename}"
    if settings.require_auth and settings.mcp_tokens:
        exp, sig = sign_download_path(filename, settings.mcp_tokens[0], ttl_seconds=3600)
        signed_path = f"{raw_path}?exp={exp}&sig={sig}"
        ttl = 3600
    else:
        signed_path = raw_path
        ttl = None

    info: dict[str, Any] = {
        "filename": filename,
        "download_path": signed_path,
        "download_url": f"{base_url}{signed_path}" if base_url else signed_path,
    }
    if ttl is not None:
        info["url_expires_in_seconds"] = ttl
    return info


@mcp.tool()
async def tela_download_video(video_id: str, ctx: Context | None = None) -> dict[str, Any]:
    """下载已完成的视频到 TELA_OUTPUT_DIR，并返回服务器路径与客户端可下载的 HTTP URL。"""
    try:
        async with TelaClient(settings) as c:
            content, headers = await c.video_content(video_id)
        path = _save_bytes(content, f"video-{video_id}", ".mp4")
        filename = Path(path).name
        dl_info = _build_download_url(filename, ctx)
        return {
            "ok": True,
            "path": path,
            **dl_info,
            "bytes": len(content),
            "content_type": headers.get("content-type", "video/mp4"),
        }
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_delete_video(video_id: str) -> dict[str, Any]:
    """删除视频任务与临时 mp4。"""
    try:
        async with TelaClient(settings) as c:
            return {"ok": True, "result": await c.delete_video(video_id)}
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_free() -> dict[str, Any]:
    """卸载显存中的权重（约 0.5s 可恢复），不停止 tela serve。"""
    try:
        async with TelaClient(settings) as c:
            return {"ok": True, "result": await c.free()}
    except Exception as e:
        return _error(e)
