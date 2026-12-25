"""MCP Server：把 tela serve 的 HTTP API 暴露成 MCP tools。

传输方式：
- stdio（默认）：本地客户端直连，无 HTTP、无 token
- streamable-http：远程客户端，可配 Bearer 入站认证

两种模式下 tools 完全一致。
"""
from __future__ import annotations

import base64
import json
import os
import uuid
from typing import Any

from pathlib import Path

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings

from .audio_client import AudioCppAPIError, AudioCppClient
from .auth_core import sign_download_path
from .config import Settings
from .tela_client import TelaAPIError, TelaClient
from .util import compact, decode_b64_image, image_value, media_payload, ref_payload, shot_payload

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
    if isinstance(e, AudioCppAPIError):
        return {"ok": False, "error": str(e), "status": e.status}
    return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def _compact(payload: dict[str, Any], **values: Any) -> dict[str, Any]:
    """只塞入非 None 字段，避免把 null 传给 tela 触发参数校验失败。"""
    return compact(payload, **values)


def _image_value(item: Any) -> Any:
    """从 OpenAI 格式的 data item 里取 b64_json，缺失则回退 url。"""
    return image_value(item)


def _validate_image_batch(
    n: int | None,
    output_format: str,
    output_compression: int | None,
) -> None:
    if output_format not in ("png", "jpeg", "webp"):
        raise ValueError("output_format 只能是 png / jpeg / webp")
    if n is not None and not 1 <= n <= 10:
        raise ValueError("n 必须在 1..10")
    if output_compression is not None and not 0 <= output_compression <= 100:
        raise ValueError("output_compression 必须在 0..100")


def _validate_mask_modifiers(
    mask: str | None,
    mask_invert: bool | None,
    mask_grow: int | None,
    mask_feather: int | None,
) -> None:
    if (mask_invert is not None or mask_grow is not None or mask_feather is not None) and not mask:
        raise ValueError("mask_invert / mask_grow / mask_feather 需要同时提供 mask")
    if mask_grow is not None and not 0 <= mask_grow <= 256:
        raise ValueError("mask_grow 必须在 0..256")
    if mask_feather is not None and not 0 <= mask_feather <= 256:
        raise ValueError("mask_feather 必须在 0..256")


@mcp.tool()
async def tela_health() -> dict[str, Any]:
    """探活：返回 tela serve 状态、GPU 与显存信息（免认证）。"""
    try:
        async with TelaClient(settings) as c:
            return {"ok": True, "health": await c.health()}
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_livez() -> dict[str, Any]:
    """进程存活探针：GET /livez。"""
    try:
        async with TelaClient(settings) as c:
            return {"ok": True, "status": await c.livez()}
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_readyz() -> dict[str, Any]:
    """服务就绪探针：GET /readyz。"""
    try:
        async with TelaClient(settings) as c:
            return {"ok": True, "status": await c.readyz()}
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_metrics() -> dict[str, Any]:
    """读取 Prometheus 文本指标：GET /metrics。"""
    try:
        async with TelaClient(settings) as c:
            return {"ok": True, "metrics": await c.metrics()}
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
async def tela_list_refmods() -> dict[str, Any]:
    """列出 tela 已安装的预编码 RefMod（tela 0.5.21+，目录 $TELA_MODELS/refmods/）。"""
    try:
        async with TelaClient(settings) as c:
            return {"ok": True, "refmods": await c.list_refmods()}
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
    latent_upscaler: str | None = None,
    lora: str | list[str] | None = None,
    spectral: str | None = None,
    step_cache: str | None = None,
    refs: list[str | dict[str, Any]] | None = None,
    n: int | None = None,
    response_format: str = "b64_json",
    output_format: str = "png",
    output_compression: int | None = None,
    save_to_disk: bool = True,
    options: list[str] | None = None,
) -> dict[str, Any]:
    """文生图（同步）。

    Args:
        prompt: 提示词。
        size: 分辨率 "WxH" 或 "0.92mp" 这类像素量写法。
        seed: 随机种子，-1 表示随机；n > 1 时后续图片按 seed+i 递增。
        model: checkpoint 名，如 "minimax-h3-image-int4.safetensors" 或 "ideogram_4.6_int8_convrot.safetensors"；
               省略用服务端启动默认值。可用 tela_list_models 查可用名。量化版本靠文件名后缀选：
               -int4.safetensors(INT4/W4A8，通用)、-nvfp4.safetensors(仅 RTX50)、
               _int8.safetensors(INT8)、_bf16.safetensors。精度默认自动推断，不用手动指定。
               切换 model 建议启动时不要固定 --sampler/--knots。
        prompt_neg: 负面提示词（tela 0.5.20+ 顶层字段 prompt-neg）。注意：Ideogram 4.6 dev 不支持 prompt_neg。
        controlnet: ControlNet checkpoint 裸名（如 "xxx_controlnet_pruned_int8.safetensors:1.0"），
                    需配合 control 使用；仅支持 ControlNet 的模型可用。只填文件名，不要路径。
        control: 结构控制素材（深度图 / 姿态骨架 / Canny 边缘），支持本机路径自动上传。
        upscaler: 像素超分模型名或别名（如 "relayvsr" / "relayvsr:x2" / "seedvr2"），只填裸名或别名。
        latent_upscaler: 潜空间超分 checkpoint 裸名（位于 latent_upscale_models/，如 SelfLift），
                         或同分辨率精修（"none:denoise=0.3:steps=4:sampler=euler"，tela 0.5.26+）。
        lora: 逐请求切换 LoRA（tela 0.5.23+），支持单字符串或列表（如 "none" 或 ["none", "foo.safetensors:1.0:branch"]）。
        spectral: DCT 频谱加速（off / on / speed，tela 0.5.23+）。
        step_cache: 多步采样缓存（off / reuse / tea / taylor / liteca）。
        refs: 参考素材列表；字符串为路径 / base64 / data URI，对象为结构化 ref。
        n: 单次生成张数 1..10（tela 0.5.22+）；省略默认 1。
        response_format: b64_json（默认）或 url；url 结果可用 tela_get_image 下载。
        output_format: png / jpeg / webp。
        output_compression: 压缩质量 0..100（jpeg/webp 生效，tela 0.5.22+）。
        save_to_disk: 默认把结果保存到本地并返回文件路径；False 则直接返回 base64。
        options: 额外参数，形如 ["denoise=0.8", "refmod=...", "snapback=off"]。
                 注意：不能传 quant / vram-budget / ram-budget / spill-dir / device / preset /
                 text-encoder / tokenizer / preview / stop-preview / save-request 等 HttpPolicy::deny 参数，
                 这些只能在服务端启动时设置。

    生图配置（来自 tela 官方指南）：
        MiniMax-H3-Image (still)  6 steps   euler  cfg 1.0  —— 全部由 checkpoint 自动推断
        Ideogram 4.6 dev          12 steps  euler  cfg 1.0  —— 禁止传 prompt_neg；默认 snapback=on
        官方要求 omit --steps / --sampler / --shift，不要手动指定。

    注意：图像接口没有顶层 steps/sampler 字段，采样配置通过 model/checkpoint 自动推断，
    不要试图在 options 里塞 steps=xxx（tela 不认）。视频请用 tela_submit_video 的 steps/sampler 参数。
    """
    try:
        _validate_image_batch(n, output_format, output_compression)
        if response_format not in ("b64_json", "url"):
            raise ValueError("response_format 只能是 b64_json / url")
        body = _compact(
            {
                "prompt": prompt,
                "size": size,
                "response_format": response_format,
                "output_format": output_format,
            },
            refs=[ref_payload(r) for r in refs] if refs else None,
            seed=seed if seed != -1 else None,
            model=model,
            prompt_neg=prompt_neg,
            controlnet=controlnet,
            control=media_payload(control) if control else None,
            upscaler=upscaler,
            latent_upscaler=latent_upscaler,
            lora=lora,
            spectral=spectral,
            step_cache=step_cache,
            n=n,
            output_compression=output_compression,
            options=options,
        )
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
    images: list[str | dict[str, Any]],
    mask: str | None = None,
    size: str = "1216x1664",
    seed: int = -1,
    model: str | None = None,
    prompt_neg: str | None = None,
    n: int | None = None,
    response_format: str = "b64_json",
    output_format: str = "png",
    output_compression: int | None = None,
    mask_invert: bool | None = None,
    mask_grow: int | None = None,
    mask_feather: int | None = None,
    controlnet: str | None = None,
    control: str | None = None,
    upscaler: str | None = None,
    lora: str | list[str] | None = None,
    spectral: str | None = None,
    step_cache: str | None = None,
    save_to_disk: bool = True,
    options: list[str] | None = None,
) -> dict[str, Any]:
    """参考图编辑 / 局部重绘（同步）。

    Args:
        prompt: 编辑描述。
        images: 参考图列表。每项支持字符串（本机文件路径自动读取并上传 / base64 / data URI，
                可带 :0.92mp / :match / :max / :prompt 等修饰后缀）或结构化对象
                {"data": "<path|data_uri>", "size": "max", "prompt_only": true}（tela 0.5.21+）。
                多张即多参考。
        mask: 遮罩图，支持本机路径/base64/data URI；给出后自动走局部重绘。
        size: 输出分辨率。
        seed: 随机种子，-1 表示随机。
        model: checkpoint 名（如 minimax-h3-image / ideogram_4.6_int8_convrot.safetensors），可用 tela_list_models 查看。
        prompt_neg: 负面提示词（tela 0.5.20+ 顶层字段 prompt-neg；Ideogram 4.6 dev 不支持）。
        n: 单次生成张数 1..10（tela 0.5.22+）；省略默认 1。
        response_format: b64_json（默认）或 url；url 结果可用 tela_get_image 下载。
        output_format: png / jpeg / webp。
        output_compression: 压缩质量 0..100（jpeg/webp 生效，tela 0.5.22+）。
        mask_invert: 是否反转遮罩（tela 0.5.21+，需提供 mask）。
        mask_grow: 遮罩扩张像素 0..256（tela 0.5.21+，需提供 mask）。
        mask_feather: 遮罩羽化像素 0..256（tela 0.5.21+，需提供 mask）。
        controlnet: ControlNet checkpoint 裸名，需配合 control 使用。
        control: 结构控制素材，支持本机路径自动上传。
        upscaler: 像素超分模型名或别名（如 "relayvsr" / "seedvr2"）。
        lora: 逐请求切换 LoRA（tela 0.5.23+），支持单字符串或列表（如 "none" 或 ["none", "foo.safetensors:1.0:branch"]）。
        spectral: DCT 频谱加速（off / on / speed，tela 0.5.23+）。
        step_cache: 多步采样缓存（off / reuse / tea / taylor / liteca）。
        save_to_disk: 默认落盘返回路径。
        options: 额外参数，如 ["denoise=0.8", "snapback=off"]（Ideogram 4.6 改图默认 snapback=on 锁背景）。
                 不能传 quant / device / preset / vram-budget 等 HttpPolicy::deny 参数（只能服务端启动设）。
    """
    if not images:
        return _error(ValueError("images 不能为空"))
    try:
        _validate_image_batch(n, output_format, output_compression)
        if response_format not in ("b64_json", "url"):
            raise ValueError("response_format 只能是 b64_json / url")
        _validate_mask_modifiers(mask, mask_invert, mask_grow, mask_feather)
        body = _compact(
            {
                "prompt": prompt,
                "images": [ref_payload(i) for i in images],  # 本机文件 → data URI，带修饰符自动转结构化 ref
                "size": size,
                "response_format": response_format,
                "output_format": output_format,
            },
            mask=media_payload(mask) if mask else None,
            seed=seed if seed != -1 else None,
            model=model,
            prompt_neg=prompt_neg,
            n=n,
            output_compression=output_compression,
            mask_invert=mask_invert,
            mask_grow=mask_grow,
            mask_feather=mask_feather,
            controlnet=controlnet,
            control=media_payload(control) if control else None,
            upscaler=upscaler,
            lora=lora,
            spectral=spectral,
            step_cache=step_cache,
            options=options,
        )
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
                saved.append({"path": _save_bytes(data, "edit", f".{output_format}"), "bytes": len(data)})
            else:
                saved.append({"remote_url": value})
        return {"ok": True, "saved": saved, "count": len(saved)}
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_get_image(
    image_id: str,
    save_to_disk: bool = True,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """下载 URL 格式图片产物：GET /v1/images/{id}/content。

    Args:
        image_id: 图片任务或 URL 路径中的图片 ID。
        save_to_disk: 默认保存到 TELA_OUTPUT_DIR；False 时返回 base64 data URI。
    """
    try:
        async with TelaClient(settings) as c:
            content, headers = await c.image_content(image_id)
        content_type = headers.get("content-type", "image/png").lower()
        if "jpeg" in content_type or "jpg" in content_type:
            mime, ext = "image/jpeg", ".jpg"
        elif "webp" in content_type:
            mime, ext = "image/webp", ".webp"
        else:
            mime, ext = "image/png", ".png"
        meta: dict[str, Any] = {"bytes": len(content), "content_type": mime}

        if not save_to_disk:
            b64 = base64.b64encode(content).decode("ascii")
            return {"ok": True, "data_uri": f"data:{mime};base64,{b64}", **meta}

        path = _save_bytes(content, f"image-{image_id}", ext)
        filename = Path(path).name
        dl_info = _build_download_url(filename, ctx)
        return {"ok": True, "path": path, **dl_info, **meta}
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_submit_video(
    prompt: str | None = None,
    shots: list[dict[str, Any]] | None = None,
    refs: list[str | dict[str, Any]] | None = None,
    images: list[str | dict[str, Any]] | None = None,
    videos: list[str | dict[str, Any]] | None = None,
    audios: list[str | dict[str, Any]] | None = None,
    frames: int | None = None,
    seconds: float | None = None,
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
    window_overlap: int | None = None,
    window_blend: str | None = None,
    window_rope: str | None = None,
    first_frame: str | None = None,
    last_frame: str | None = None,
    remake: str | None = None,
    pins: str | None = None,
    keyframe_until: float | None = None,
    extend: str | list[str] | None = None,
    dub: str | None = None,
    guidance: str | None = None,
    slg: str | None = None,
    mask: str | None = None,
    mask_invert: bool | None = None,
    mask_grow: int | None = None,
    mask_feather: int | None = None,
    dial: str | None = None,
    controlnet: str | None = None,
    control: str | None = None,
    upscaler: str | None = None,
    latent_upscaler: str | None = None,
    lora: str | list[str] | None = None,
    spectral: str | None = None,
    step_cache: str | None = None,
    video_codec: str | None = None,
    video_preset: str | None = None,
    preview: bool | str | None = None,
) -> dict[str, Any]:
    """提交异步视频任务，返回 job id，随后用 tela_list_videos / tela_get_video / tela_get_video_preview 轮询。

    Args:
        prompt: 提示词（与 shots 互斥；纯像素超分任务可省略）。
        shots: 多镜头分镜数组（tela 0.5.26+，与 prompt 互斥）。每个元素为镜头对象，如
               [{"prompt": "...", "frames": 73, "seed": 1}, {"prompt": "...", "frames": 73}]；
               镜头内的 refs / first_frame / extend 等本地路径会自动上传。
        refs: 参考素材列表（图片/视频/音频都放这里）。每项支持字符串（本机路径自动上传 / base64 / data URI，
              可带 :0.92mp / :match / :max / :w0-2 / :prompt 等修饰）或结构化对象
              {"data": "<path|data_uri>", "size": "max", "window": "0-1", "prompt_only": true}（tela 0.5.21+）；
              多个视频时 audio 自动默认 generate。
        images / videos / audios: 与 refs 等价的类型化参考数组；官方服务端会把它们合并为 refs。
        frames: 帧数（与 seconds 二选一）。
        seconds: 视频时长（秒，(0, 120]；未传 frames 时按模型默认 fps 折算帧数）。
        size: 分辨率 "WxH" 或 "0.92mp"。
        seed: 随机种子，-1 表示随机。
        audio: forced / generate / none，或 forced:0-5s 这类区间写法。
        steps: 采样步数。必须与模型/distiller 配套（见下方 STEPS 对照表）；不填用服务端默认。
        cfg: CFG 值，蒸馏模型通常 1.0。注意：tela 0.5.26+ 在 H3 上 cfg > 1.0 时必须传非空 prompt_neg。
        sampler: 采样器，必须与模型配套（见下方 STEPS 对照表）。
                 可选 lcm / euler / piflow / res_2s / dpmpp_2m 等；不填用服务端默认。
        prompt_neg: 负面提示词（tela 0.5.20+ 顶层字段 prompt-neg）。
        crf: MP4 质量 0..51，越小越好（如 18）。
        pix_fmt: yuv420p（默认）或 yuv444p。
        window_frames: 窗口化生成的窗口帧数；0 表示单遍（关闭窗口）。
        window_overlap: 跨窗口重叠帧数。
        window_blend: 跨窗口混合模式（auto / warmup / pin / average）。
        window_rope: 窗口 RoPE 时钟（local / global）。
        first_frame / last_frame: 首帧 / 尾帧素材（本机路径自动上传）。
        remake: remake 视频素材（本机路径自动上传）。
        pins: 参考图固定到输出帧的索引列表，CSV 形式，如 "0,19" 或 "none,0"。
        keyframe_until: 保留固定关键帧的 sigma 阈值；0 表示关闭。
        extend: 无缝视频+音频续写素材（tela 0.5.21+），支持单个字符串或列表，本机路径自动上传，
                可带修饰后缀如 "intro.mp4:39" / "intro.mp4:39:at=0:no-audio:soft"。
        dub: 无损视频配音源视频（tela 0.5.21+，跳过视频 VAE 解码，-c:v copy 无损混流新生成音轨），
             支持本机路径自动上传。
        guidance: 组合引导阶段（tela 0.5.21+，用于 base 模型 cfg > 1.0），如 "zero-star,tcfg,norm=1.0"。
        slg: Skip-Layer Guidance（tela 0.5.21+），如 "7,8,9:scale=2.5:range=0.1..0.5"。
        mask: 遮罩素材（支持本机路径自动上传）。
        mask_invert / mask_grow / mask_feather: 遮罩反转 / 扩张(0..256) / 羽化(0..256)（tela 0.5.21+，需提供 mask）。
        dial: steering vector checkpoint 裸名（tela 0.5.20+，只填文件名）。
        controlnet: ControlNet checkpoint 裸名（如 "xxx_pruned_int8.safetensors:1.0"），需配合 control。
        control: 结构控制素材（深度/姿态/Canny），本机路径自动上传。
        upscaler: 像素超分模型名或别名（如 "relayvsr" / "relayvsr-x4" / "seedvr2"），用于解码后像素级超分。
        latent_upscaler: 潜空间超分 checkpoint 裸名（位于 latent_upscale_models/，如
                         "minimax_h3_temporal_upscaler_4x_desmear_v2_bf16.safetensors" 或
                         "minimax_h3_latent_upscaler_3d_bf16.safetensors:6+2:size=1920x1088"），
                         支持修饰符 :S1+S2 / :split=<sigma> / :size=WxH / :x<scale> / :denoise=<d> /
                         :steps=<n> / :sampler=<name>，以及同分辨率精修 "none:denoise=0.3:steps=4:sampler=euler"（tela 0.5.26+）。
        preview: 实时预览模式（tela 0.5.26+）：True / False / "auto" / "on" / "off" / "linear" / "vae"
                 （可附 :fps=<N>）。开启后任务进行中可用 tela_get_video_preview 拉取最新预览 PNG。
        video_codec: 视频编码器（libx264 / h264_nvenc / auto）。
        video_preset: 编码预设（如 fast / medium / slow / p4 等，随 video_codec 而定）。
        options: 额外参数，形如 ["spark=on", "window-blend=pin"]。不要传 quant/vram-budget/
                 ram-budget/spill-dir/device/preset/text-encoder/preview/stop-preview/save-request 等
                 HttpPolicy::deny 参数（quant 等硬件策略只能服务端启动设；preview 请用本工具顶层参数）。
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
        Base MiniMax-H3 (未蒸馏)   25-32   euler     1.0 (快) 或 4.5-5.0 (2x DiT + 必填 prompt_neg)

    lora / spectral / step_cache（tela 0.5.23–0.5.26）：
        lora: 逐请求切换 LoRA，支持单字符串或列表（如 "none"、["none", "xxx.safetensors:1.0:branch"]）。
              注意同家族请求默认沿用启动时的 --lora，如需替换请先传 "none" 再跟新 LoRA。
        spectral: DCT 频谱加速（off / on / speed）。
        step_cache: 多步采样缓存（off / reuse / tea / taylor / liteca，liteca 提速 >=10 步 ODE）。
    拿不准 steps/sampler 时不要传，让服务端按 checkpoint 自动推断，通常最稳。
    """
    if prompt and shots:
        return _error(ValueError("shots 不能与 prompt 同时传入"))
    if seconds is not None and not 0 < seconds <= 120:
        return _error(ValueError("seconds 必须在 (0, 120]"))
    try:
        _validate_mask_modifiers(mask, mask_invert, mask_grow, mask_feather)
        if window_overlap is not None and window_overlap < 0:
            raise ValueError("window_overlap 必须 >= 0")
        if keyframe_until is not None and not 0 <= keyframe_until <= 1:
            raise ValueError("keyframe_until 必须在 0..1")
        extend_payload: str | list[str] | None = None
        if isinstance(extend, list):
            extend_payload = [media_payload(e) for e in extend]
        elif isinstance(extend, str):
            extend_payload = media_payload(extend)

        body = _compact(
            {},
            prompt=prompt if prompt else None,
            shots=[shot_payload(s) for s in shots] if shots else None,
            refs=[ref_payload(r) for r in refs] if refs else None,
            images=[ref_payload(r) for r in images] if images else None,
            videos=[ref_payload(r) for r in videos] if videos else None,
            audios=[ref_payload(r) for r in audios] if audios else None,
            frames=frames,
            seconds=seconds,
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
            window_overlap=window_overlap,
            window_blend=window_blend,
            window_rope=window_rope,
            first_frame=media_payload(first_frame) if first_frame else None,
            last_frame=media_payload(last_frame) if last_frame else None,
            remake=media_payload(remake) if remake else None,
            pins=pins,
            keyframe_until=keyframe_until,
            extend=extend_payload,
            dub=media_payload(dub) if dub else None,
            guidance=guidance,
            slg=slg,
            mask=media_payload(mask) if mask else None,
            mask_invert=mask_invert,
            mask_grow=mask_grow,
            mask_feather=mask_feather,
            dial=dial,
            controlnet=controlnet,
            control=media_payload(control) if control else None,
            upscaler=upscaler,
            latent_upscaler=latent_upscaler,
            lora=lora,
            spectral=spectral,
            step_cache=step_cache,
            video_codec=video_codec,
            video_preset=video_preset,
            preview=preview,
            options=options,
        )
        async with TelaClient(settings) as c:
            job = await c.submit_video(body)
        return {"ok": True, "job": job, "hint": "用 tela_get_video(video_id=...) 轮询状态"}
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_remix_video(
    video_id: str,
    prompt: str,
    model: str | None = None,
    size: str | None = None,
    frames: int | None = None,
    seconds: float | None = None,
    seed: int = -1,
    steps: int | None = None,
    cfg: float | None = None,
    sampler: str | None = None,
    audio: str | None = None,
    prompt_neg: str | None = None,
    crf: int | None = None,
    pix_fmt: str | None = None,
    window_frames: int | None = None,
    window_overlap: int | None = None,
    window_blend: str | None = None,
    window_rope: str | None = None,
    pins: str | None = None,
    keyframe_until: float | None = None,
    guidance: str | None = None,
    slg: str | None = None,
    upscaler: str | None = None,
    latent_upscaler: str | None = None,
    lora: str | list[str] | None = None,
    spectral: str | None = None,
    step_cache: str | None = None,
    video_codec: str | None = None,
    video_preset: str | None = None,
    preview: bool | str | None = None,
    options: list[str] | None = None,
) -> dict[str, Any]:
    """基于已完成视频任务进行 Remix（tela 0.5.22+，POST /v1/videos/{id}/remix）。

    服务端会自动挂载原任务完成的 MP4，并继承其模型、分辨率、帧数与预览模式（除非本次参数显式覆盖）。
    返回的异步任务对象包含 remixed_from_video_id，后续用 tela_get_video / tela_download_video 轮询与下载。
    """
    if seconds is not None and not 0 < seconds <= 120:
        return _error(ValueError("seconds 必须在 (0, 120]"))
    body = _compact(
        {"prompt": prompt},
        model=model,
        size=size,
        frames=frames,
        seconds=seconds,
        seed=seed if seed != -1 else None,
        steps=steps,
        cfg=cfg,
        sampler=sampler,
        audio=audio,
        prompt_neg=prompt_neg,
        crf=crf,
        pix_fmt=pix_fmt,
        window_frames=window_frames,
        window_overlap=window_overlap,
        window_blend=window_blend,
        window_rope=window_rope,
        pins=pins,
        keyframe_until=keyframe_until,
        guidance=guidance,
        slg=slg,
        upscaler=upscaler,
        latent_upscaler=latent_upscaler,
        lora=lora,
        spectral=spectral,
        step_cache=step_cache,
        video_codec=video_codec,
        video_preset=video_preset,
        preview=preview,
        options=options,
    )
    try:
        async with TelaClient(settings) as c:
            job = await c.remix_video(video_id, body)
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
    """轮询视频任务状态。status: queued | in_progress | completed | failed（0.5.26+ 含 preview_available / preview_seq）。"""
    try:
        async with TelaClient(settings) as c:
            return {"ok": True, "job": await c.get_video(video_id)}
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_get_video_events(
    video_id: str,
    timeout: float = 30.0,
    max_events: int = 100,
) -> dict[str, Any]:
    """读取视频任务 SSE 进度事件：GET /v1/videos/{id}/events。

    Args:
        video_id: 视频任务 ID。
        timeout: SSE 读取超时秒数，1..300。
        max_events: 最多返回事件数，1..1000；遇到 completed / failed 会提前结束。
    """
    if not 1 <= timeout <= 300:
        return _error(ValueError("timeout 必须在 1..300 秒"))
    if not 1 <= max_events <= 1000:
        return _error(ValueError("max_events 必须在 1..1000"))
    try:
        async with TelaClient(settings) as c:
            events = await c.video_events(video_id, timeout=timeout, max_events=max_events)
        terminal = bool(events) and events[-1].get("event") in {"completed", "failed"}
        return {"ok": True, "events": events, "terminal": terminal}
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
async def tela_get_video_preview(
    video_id: str,
    save_to_disk: bool = True,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """获取进行中视频任务的最新实时预览帧 PNG（tela 0.5.26+，GET /v1/videos/{id}/preview）。

    仅当任务 status == in_progress 且已产出预览帧（tela_get_video 中 preview_available == true）时返回 200；
    首帧之前或任务完成后会返回 404。
    """
    try:
        async with TelaClient(settings) as c:
            content, headers = await c.video_preview(video_id)
        meta: dict[str, Any] = {
            "bytes": len(content),
            "content_type": headers.get("content-type", "image/png"),
        }
        for hdr, key in (
            ("x-tela-preview-step", "step"),
            ("x-tela-preview-steps", "steps"),
            ("x-tela-preview-seq", "seq"),
        ):
            raw_v = headers.get(hdr)
            if raw_v is not None and raw_v.isdigit():
                meta[key] = int(raw_v)

        if not save_to_disk:
            b64 = base64.b64encode(content).decode("ascii")
            return {"ok": True, "data_uri": f"data:image/png;base64,{b64}", **meta}

        path = _save_bytes(content, f"preview-{video_id}", ".png")
        filename = Path(path).name
        dl_info = _build_download_url(filename, ctx)
        return {"ok": True, "path": path, **dl_info, **meta}
    except Exception as e:
        return _error(e)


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
async def tela_list_tts_models() -> dict[str, Any]:
    """列出 audio.cpp TTS 服务已配置的语音合成模型。"""
    try:
        async with AudioCppClient(settings) as c:
            return {"ok": True, "models": await c.list_models()}
    except Exception as e:
        return _error(e)


@mcp.tool()
async def tela_tts_speak(
    text: str,
    model_id: str = "qwen3-tts-0.6b-base-q8",
    voice: str | None = None,
    reference_audio: str | None = None,
    reference_text: str | None = None,
    language: str | None = None,
    seed: int | None = None,
    temperature: float | None = None,
    top_k: int | None = None,
    top_p: float | None = None,
    repetition_penalty: float | None = None,
    max_tokens: int | None = None,
    instruct: str | None = None,
    options: dict[str, Any] | None = None,
    save_to_disk: bool = True,
    ctx: Context | None = None,
) -> dict[str, Any]:
    """用 audio.cpp / Qwen3-TTS 合成语音，返回 WAV 文件路径或 data URI。

    Args:
        text: 要朗读的文本。
        model_id: audio.cpp 模型 ID；默认使用已加载的 qwen3-tts-0.6b-base-q8。
        voice: 服务端预设或模型原生音色；参考音色克隆时可省略。
        reference_audio: 音色克隆参考 WAV，支持本机路径、base64 或 data URI；需同时提供 reference_text。
        reference_text: reference_audio 对应的参考音频文本；需同时提供 reference_audio。
        language: 目标语言代码；省略由模型自动判断。
        seed: 采样种子。
        temperature: 主 codec 采样温度。
        top_k: 主 codec top-k 采样上限，0 关闭。
        top_p: 主 codec nucleus sampling 上限。
        repetition_penalty: 重复惩罚系数。
        max_tokens: 每个文本块最多生成 codec 帧数。
        instruct: 自然语言音色/风格指令。
        options: 模型专属请求参数，透传给 audio.cpp 的 options 对象。
        save_to_disk: 默认保存到 TELA_OUTPUT_DIR；False 时返回 base64 WAV data URI。
    """
    if not text.strip():
        return _error(ValueError("text 不能为空"))
    if bool(reference_audio) != bool(reference_text):
        return _error(ValueError("reference_audio 与 reference_text 必须同时提供或同时省略"))

    try:
        voice_ref = media_payload(reference_audio) if reference_audio else None
        body = _compact(
            {
                "model": model_id,
                "input": text,
                "response_format": "wav",
            },
            voice=voice,
            voice_ref=voice_ref,
            reference_text=reference_text,
            language=language,
            seed=seed,
            temperature=temperature,
            top_k=top_k,
            top_p=top_p,
            repetition_penalty=repetition_penalty,
            max_tokens=max_tokens,
            instruct=instruct,
            options=options,
        )
        timing: Any = None
        async with AudioCppClient(settings) as c:
            content, headers = await c.speak(body)
        content_type = headers.get("content-type", "audio/wav").lower()

        if "json" in content_type:
            decoded = json.loads(content.decode("utf-8", "replace"))
            raw_audio = decoded.get("audio")
            if not isinstance(raw_audio, str):
                raise ValueError("audio.cpp JSON 响应缺少 audio 字段")
            content = base64.b64decode(raw_audio)
            timing = decoded.get("timing")

        meta: dict[str, Any] = {"bytes": len(content), "content_type": "audio/wav"}
        if timing is not None:
            meta["timing"] = timing

        if not save_to_disk:
            b64 = base64.b64encode(content).decode("ascii")
            return {"ok": True, "data_uri": f"data:audio/wav;base64,{b64}", **meta}

        path = _save_bytes(content, "tts", ".wav")
        filename = Path(path).name
        dl_info = _build_download_url(filename, ctx)
        return {"ok": True, "path": path, **dl_info, **meta}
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
