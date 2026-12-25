# tela-mcp

![tela-mcp logo](docs/images/logo.svg)

![tela-mcp badges](docs/images/badges.svg)

## 目录

- [概述](#概述)
- [快速开始](#快速开始)
- [请求生命周期](#请求生命周期)
- [传输模式](#传输模式)
- [客户端配置](#客户端配置)
- [远程访问](#远程访问)
- [工具列表](#工具列表)
- [认证体系](#认证体系)
- [图片上传](#图片上传)
- [模型与量化](#模型与量化)
- [环境变量](#环境变量)
- [项目结构](#项目结构)
- [测试](#测试)
- [许可证](#许可证)

---

## 概述

本项目将 [tela](https://github.com/sfumato-ai/tela) 的 `tela serve` HTTP API 封装为 **MCP（Model Context Protocol）工具集**，使 Claude Desktop、Cursor 等 AI 客户端能够直接调用 tela 的 C++ / CUDA 推理能力生成图像与视频。它是一个**协议适配与鉴权代理层**，不包含推理引擎本身，也不修改 tela 的任何代码。

**核心原则：出站认证强制。** 未配置后端 API Key 时服务启动即失败，绝不向 tela 发出匿名请求。这是不可关闭的硬性约束——即便入站认证被显式关闭，出站认证依然生效。

- **双层认证** —— 入站 Bearer Token（客户端 → MCP）与出站 API Key（MCP → tela）相互独立，职责不同
- **两种传输** —— stdio（本地直连）与 streamable-http（网络访问），工具集完全一致
- **安全暴露** —— 推荐 cloudflared 隧道，MCP 只监听 `127.0.0.1`，防火墙零入站放行
- **逐请求控制** —— 模型、steps、sampler、cfg、负面提示词、ControlNet 等按调用覆盖；媒体文件本地读取后内联上传
- **22 个工具** —— 覆盖健康/就绪/指标探针、图像生成/编辑与 URL 产物下载、异步视频任务/分镜/Remix/SSE 事件/实时预览/列表、audio.cpp TTS 语音合成、模型与 RefMod 探查及显存管理
- **对齐上游 0.5.26 HTTP API** —— 支持多镜头 `shots`、实时预览 `GET /v1/videos/{id}/preview`、SSE `GET /v1/videos/{id}/events`、URL 图片产物 `GET /v1/images/{id}/content`、逐请求 `lora` / `spectral` / `step_cache` / `video_codec` / `video_preset`、`latent_upscaler` 同分辨率精修、`extend` / `dub` / `guidance` / `slg`、`GET /v1/refmods` 与 `POST /v1/videos/{id}/remix`

---

## 架构

![系统架构与双层认证](docs/images/architecture.svg)

两道认证各司其职：**入站 token** 由服务端生成、发给客户端，只用于证明「调用者有权使用这个 MCP」；**出站 key** 是 tela 后端的唯一凭据，对客户端不可见。即使入站认证关闭，出站认证依然强制。

---

## 快速开始

### 前置要求

- Python 3.10+
- 一张支持的 NVIDIA GPU（如 RTX 4090 24GB，sm_86 / sm_89 / sm_120）
- 约 12–22 GB 磁盘空间放 checkpoint（取决于量化版本）

### 1. 安装 tela

官方一键脚本（Linux x86_64），安装 portable fatbin 并自动运行 `tela doctor`：

```bash
curl -fsSL https://raw.githubusercontent.com/sfumato-ai/tela/main/install.sh | sh
```

Windows（PowerShell）：

```powershell
irm https://raw.githubusercontent.com/sfumato-ai/tela/main/install.ps1 | iex
```

|                                         |                                              |
| --------------------------------------- | -------------------------------------------- |
| 可选环境变量：\`TELA_CUDA=cu134                | cu128`（按驱动版本选）、`TELA_VERSION`（默认 `latest\`）、 |
| `TELA_INSTALL_DIR`（默认 `~/.local`）。验证安装： |                                              |

```bash
tela doctor
```

> 源码编译、ARM64 / DGX Spark、手动下载压缩包等方式见  
> [tela 官方 README — Getting Started](https://github.com/sfumato-ai/tela#getting-started)。

### 2. 准备模型

tela 从 `$TELA_MODELS`（回退 `$COMFYUI_MODELS`）查找 `.safetensors`。把 checkpoint 放进对应目录，例如：

```bash
mkdir -p ~/.local/share/tela/models/diffusion_models
export TELA_MODELS=~/.local/share/tela/models
# 将 checkpoint 放入 diffusion_models/，例如 minimax-h3-ref2va-int4.safetensors
```

模型需自行下载（如 Hugging Face 上的 `sfumato-ai/MiniMax-H3-INT4` 等）。服务启动后用  
`GET /v1/models` 或在 MCP 里调 `tela_list_models` 确认已被识别。

### 3. 启动 tela serve 并设置 API Key

`--checkpoint` 指定默认模型，`--listen` 指定监听地址。API Key 二选一，**不要混用**  
`TELA_API_KEY` 与 `--api-key-file`——tela 的 `resolve_key()` 中二者互斥，文件优先：

```bash
# 方式 A：环境变量（简单）
TELA_API_KEY=your-secret tela serve \
  --checkpoint minimax-h3-ref2va-int4.safetensors \
  --listen 127.0.0.1:8765

# 方式 B：密钥文件（推荐，密钥不进 ps / shell history）
echo -n your-secret > /etc/tela/api.key && chmod 600 /etc/tela/api.key
tela serve \
  --checkpoint minimax-h3-ref2va-int4.safetensors \
  --listen 127.0.0.1:8765 \
  --api-key-file /etc/tela/api.key
```

验证 key 生效：

```bash
curl -fsS http://127.0.0.1:8765/v1/models -H "Authorization: Bearer your-secret"
```

### 4. 克隆本仓库并运行 MCP

```bash
git clone https://github.com/Chsengni/tela-mcp.git
cd tela-mcp

cp .env.example .env
# 编辑 .env：必填 TELA_API_KEY（与上面 tela serve 的 key 一致）
pip install -e .

tela-mcp                                  # 默认 stdio，本地客户端直连
# 或
tela-mcp --transport streamable-http --port 8000   # 网络模式，只监听 127.0.0.1
```

---

## 请求生命周期

以一次「生成图像」调用为例，展示两层认证与媒体上传的完整路径：

![请求生命周期时序图](docs/images/sequence.svg)

每一步都可能失败并快速返回，错误不会携带任何密钥信息。

---

## 传输模式

| 维度   | stdio                            | streamable-http      |
| ---- | -------------------------------- | -------------------- |
| 典型场景 | 本地客户端直连（Claude Desktop / Cursor） | 远程/多客户端共享            |
| 传输通道 | 进程标准输入输出                         | HTTP POST `/mcp`     |
| 入站认证 | 不适用（靠系统账户权限）                     | Bearer Token，默认开启    |
| 网络监听 | 无                                | 默认仅 `127.0.0.1:8000` |
| 多用户  | 每客户端独立进程                         | 多客户端共享一个服务           |
| 凭据来源 | 客户端 env 传入                       | 服务端 `.env` 配置        |

> 无论哪种模式，出站到 tela 的认证都是强制的——区别只在于「客户端如何连到 MCP」。

---

## 客户端配置

**stdio（本地）**

```json
{
  "mcpServers": {
    "tela": {
      "command": "tela-mcp",
      "env": { "TELA_API_KEY": "your-secret" }
    }
  }
}
```

**streamable-http（本机或局域网）**

```json
{
  "mcpServers": {
    "tela": {
      "url": "http://127.0.0.1:8000/mcp",
      "headers": { "Authorization": "Bearer <MCP_AUTH_TOKEN>" }
    }
  }
}
```

入站 token 由服务端生成并分发给客户端；服务端可配置多个 token（逗号分隔）以便轮换，详见[认证体系](#认证体系)。

---

## 远程访问

MCP 默认只监听 `127.0.0.1:8000`。公网访问推荐 cloudflared 隧道：由本机主动建立出站加密连接，把公网 HTTPS 请求转发到本地端口，防火墙无需放行任何入站端口。

![cloudflared 隧道拓扑](docs/images/tunnel.svg)

**临时隧道**（测试用，域名随机、重启即变）：

```bash
cloudflared tunnel --url http://127.0.0.1:8000
# 输出形如 https://abcd-efgh.trycloudflare.com
```

客户端把 `url` 换成隧道地址即可：

```json
{
  "mcpServers": {
    "tela": {
      "url": "https://mcp.example.com/mcp",
      "headers": { "Authorization": "Bearer <MCP_AUTH_TOKEN>" }
    }
  }
}
```

固定域名（Named Tunnel）、DNS 绑定、systemd 服务化、Host 白名单等完整步骤见 [cloudflared/README.md](cloudflared/README.md)。

---

## 工具列表

| 工具                                    | 说明                             |
| ------------------------------------- | ------------------------------ |
| `tela_health`                         | 探活、GPU/显存状态（免认证端点）             |
| `tela_livez` / `tela_readyz` / `tela_metrics` | 存活探针、就绪探针与 Prometheus 指标 |
| `tela_config_info`                    | 配置摘要，密钥脱敏，排查认证问题               |
| `tela_list_models` / `tela_get_model` | 列出 / 查看 checkpoint             |
| `tela_list_refmods`                   | 列出已安装的预编码 RefMod（tela 0.5.21+） |
| `tela_generate_image`                 | 文生图，支持批量 `n`、`lora` 与压缩质量，默认落盘  |
| `tela_edit_image`                     | 参考图编辑 / 局部重绘，支持遮罩修饰与结构化参考      |
| `tela_get_image`                      | 下载 `response_format: "url"` 的图片产物（`GET /v1/images/{id}/content`） |
| `tela_submit_video`                   | 提交异步视频任务（含分镜、续写、配音、潜空间超分等）     |
| `tela_remix_video`                    | 基于已完成视频任务进行 Remix（tela 0.5.22+） |
| `tela_list_videos`                    | 列出视频任务、分页、批量查状态（tela 0.5.19+）  |
| `tela_get_video`                      | 轮询任务状态（含 `preview_available`）  |
| `tela_get_video_events`               | 读取视频任务 SSE 进度事件（progress / completed / failed） |
| `tela_get_video_preview`              | 获取进行中视频任务的实时预览 PNG（tela 0.5.26+） |
| `tela_download_video`                 | 下载完成的 mp4 到本地并返回签名下载链接         |
| `tela_delete_video`                   | 删除任务与临时文件                      |
| `tela_list_tts_models` / `tela_tts_speak` | 列出 audio.cpp TTS 模型并合成 WAV 语音 |
| `tela_free`                           | 卸载显存权重，不停止服务                   |

每个工具的 docstring 就是 AI 看到的 API 文档——MCP `tools/list` 会把 docstring 作为 description 返回。要调整 AI 对参数的理解，修改对应 docstring 即可，无需改动协议层。

### 0.5.20 ~ 0.5.26 新增能力

- **`tela_get_video_preview`**（0.5.26+）：拉取进行中视频任务的最新实时预览帧 PNG（`GET /v1/videos/{id}/preview`），附带 `step`/`steps`/`seq` 元数据；在 `tela_submit_video` / `tela_remix_video` 通过顶层 `preview` 参数启用。
- **多镜头分镜 `shots`**（0.5.26+）：`tela_submit_video` 支持传 `shots` 数组（与 `prompt` 互斥），每个镜头对象内的本地媒体路径会自动内联上传。
- **逐请求 `lora` 与加速选项**（0.5.23–0.5.26+）：支持 `lora`（单字符串或列表，如 `["none", "xxx.safetensors:1.0:branch"]`）、`spectral`（DCT 频谱加速）、`step_cache`（含 `liteca`）、`video_codec`、`video_preset`。
- **`tela_list_refmods`**（0.5.21+）：列出 `$TELA_MODELS/refmods/` 下可用的预编码 RefMod。
- **`tela_remix_video`**（0.5.22+）：基于已完成视频任务直接 Remix（`POST /v1/videos/{id}/remix`），自动复用源视频与分辨率/帧数/预览模式。
- **`latent_upscaler` 与 `upscaler` 明确区分**：
  - `latent_upscaler`：潜空间超分 checkpoint 裸名（从 `latent_upscale_models/` 解析，如 `minimax_h3_temporal_upscaler_4x_desmear_v2_bf16.safetensors` 或 `...:6+2:size=1920x1088`），0.5.26+ 还支持同分辨率精修（`none:denoise=0.3:steps=4:sampler=euler`）及 `:steps=<n>` / `:sampler=<name>`。
  - `upscaler`：解码后像素超分模型名或别名（如 `relayvsr` / `relayvsr-x4` / `seedvr2`）。
- **视频与图像其他字段**：`seconds`、`extend`、`dub`、`guidance`、`slg`、`mask` + `mask_invert`/`mask_grow`/`mask_feather`、`n`（1–10）、`output_compression`（0–100）、结构化 `refs` / `images`、`tela_list_videos`、`prompt_neg`（H3 下 `cfg > 1.0` 时必填）、`crf`、`pix_fmt`、`window_frames`、`first_frame`/`last_frame`、`remake`、`dial`、`controlnet` + `control`。

---

## 认证体系

### 出站：MCP → tela（强制）

| 场景         | 配置                                                     | 实际发出的头                      |
| ---------- | ------------------------------------------------------ | --------------------------- |
| Bearer（默认） | `TELA_API_KEY=xxx`，`TELA_API_KEY_HEADER=authorization` | `Authorization: Bearer xxx` |
| x-api-key  | `TELA_API_KEY=xxx`，`TELA_API_KEY_HEADER=x-api-key`     | `x-api-key: xxx`            |
| 未配 key     | —                                                      | **启动即失败**，绝不匿名调用后端          |

密钥支持 inline 或 `*_FILE` 文件两种方式（推荐文件方式，避免进入 `ps` / shell history），读取时拒绝 CR/LF 注入。

> 注意：tela 服务端**只支持单个 API Key**（`auth.h` 的 `resolve_key()` 返回单个字符串），所有 MCP 请求共用这一个。但该 key 对客户端不可见——客户端只持有 MCP 的入站 token。

### 入站：客户端 → MCP（仅 HTTP 模式）

- `stdio`：无 HTTP 层，不适用；靠系统账户权限控制谁能启动进程
- `streamable-http`：默认要求 `Authorization: Bearer <MCP_AUTH_TOKEN>`
- 多个 token 逗号分隔可轮换；使用 `hmac.compare_digest` 常量时间比较，防时序侧信道
- `MCP_REQUIRE_AUTH=false` 可关闭入站认证（**不影响**出站强制认证）

当前入站只回答「token 是否在白名单中」，不绑定用户身份、不记录调用审计。如需可审计的多用户体系，需自行扩展 token → 用户映射。

---

## 图片上传

`tela_edit_image` 与 `tela_submit_video` 的 `images`、`mask`、`refs` 支持四种输入，由 `media_payload()` 自动识别：

![图片上传流程](docs/images/media-flow.svg)

| 你传什么                        | MCP 怎么处理                           | 适用场景                  |
| --------------------------- | ---------------------------------- | --------------------- |
| 本机文件路径，如 `C:\img\face.png`  | **MCP 读文件 → 转 data URI → 发给 tela** | 最常用，MCP 与 tela 不同机也能用 |
| `data:image/png;base64,...` | 原样透传                               | 已有内联数据                |
| 纯 base64 字符串                | 原样透传                               | 上游已编码好                |
| tela 机器上的路径（本机不存在）          | 原样透传，由 tela 解析                     | 同机且文件在 tela 侧         |

路径可带 tela 修饰后缀（如 `sheet.png:0.92mp`、`clip.mp4:w768`），会随 data URI 一并发送。

**调用示例**

```json
{
  "prompt": "Candid daylight cafe portrait matching the reference subject",
  "images": ["C:\\Users\\me\\Pictures\\face.png"],
  "size": "1216x1664",
  "seed": 42
}
```

```json
{
  "prompt": "赛博城市夜景，慢推镜头",
  "refs": ["D:\\assets\\sheet.png:0.92mp", "D:\\assets\\guide.mp4"],
  "frames": 73
}
```

要点：

- 路径是**运行 MCP 这台机器上的**，不是 tela 服务器的——MCP 负责读文件并内联上传
- 单文件默认上限 **64 MB**（`util.media_payload` 的 `max_bytes`），超出报错
- 生成结果默认落盘到 `TELA_OUTPUT_DIR` 并返回路径，不把大 base64 塞回对话
- tela 没有独立的上传接口，图片随生成请求一起传；同一张图反复用每次都要重新传

---

## 模型与量化

每次请求从服务端启动参数重置后再套本次覆盖，逐请求控制、互不干扰。

### 切换模型

```json
{
  "prompt": "Overcast architectural photo of a quiet canal at dawn",
  "model": "still-int4.safetensors",
  "size": "3552x4736",
  "seed": 10
}
```

- 可用名称用 `tela_list_models` 查询（读 `GET /v1/models`）
- 不填则使用服务端启动默认值
- 权重是热的：同系列连续调用无显存漂移；跨系列会重新加载权重
- 跨系列切换时，启动阶段别固定 `--sampler` / `--knots`，让 tela 按 checkpoint 自动推断 schedule

### 量化版本

**量化版本编码在 checkpoint 文件名中**，不是单独的「版本」参数——传哪个模型名就是哪个精度：

| 文件名后缀                | 精度                 | 适用硬件                           |
| -------------------- | ------------------ | ------------------------------ |
| `-int4.safetensors`  | INT4 / W4A8，11.8GB | 通用（RTX 30/40/50）               |
| `-nvfp4.safetensors` | NVFP4，12.83GB      | 仅 Blackwell（RTX 50 / PRO 6000） |
| `_int8.safetensors`  | INT8，21GB          | 通用，质量最高、显存最多                   |
| `_bf16.safetensors`  | BF16               | LoRA / 编码器用得多                  |

DiT / text / attn 的实际精度**默认自动推断**（`dit` 按 checkpoint、`text=auto` 按硬件、`attn` 按架构），通常无需手动指定。例：传 `model="minimax-h3-ref2va-int4.safetensors"` 即 INT4 版，无需再传任何精度参数。

只有特殊场景才需要覆盖精度，例如装了 4bit 权重但想要全 INT8 质量：

```bash
# 在 tela serve 启动时加（逐请求改不了）
tela serve --checkpoint model-int4.safetensors --quant dit=int8 --quant text=int8 ...
```

**硬件红线**（传错直接被拒）：

| GPU                      | DiT 可用                           | 禁止                           |
| ------------------------ | -------------------------------- | ---------------------------- |
| RTX 30（Ampere sm_86）     | w4a8 / int8                      | nvfp4, nvfp4a8, attn=fp4     |
| RTX 40（Ada sm_89）        | w4a8 / int8                      | 同上                           |
| RTX 50（Blackwell sm_120） | nvfp4（最快）/ nvfp4a8 / w4a8 / int8 | dit=w4a4, vae-video-dec=int4 |


### 逐请求 vs 仅启动

`quant`、`vram-budget`、`ram-budget`、`spill-dir`、`device`、`stop-preview`、`save-request` 等参数在 tela 中标记为 `HttpPolicy::deny`——**只能通过启动参数设置，不能放进 MCP 工具的 `options` 逐请求传**，否则后端返回 400。

| 可逐请求（顶层字段或 options）                            | 仅启动可设（deny）                                       |
| -------------------------------------------------- | ------------------------------------------------- |
| `spark`, `spark-topk`, `spark-warmup`, `spark-reblock-reuse` | `vram-budget`, `ram-budget`, `spill-dir`      |
| `step-cache`, `step-cache-thresh`, `window-frames`, `window-overlap` | `quant`, `gpu-limit`, `cuda-graph`  |
| `cfg`, `sampler`, `steps`, `denoise`, `megapixels` | `reset`, `device`, `models`, `preset`          |
| `prompt-neg`, `crf`, `pix-fmt`, `video-codec`, `video-preset` | `text-encoder`, `tokenizer`, `encode-cache` |
| `dial`, `upscaler`, `latent-upscaler`, `controlnet`, `control`（裸模型名/媒体） | `residency`, `prompt-refs`, `stop-preview`, `save-request` |
| `extend`, `dub`, `guidance`, `slg`, `mask_invert`/`mask_grow`/`mask_feather`, `n` | `options` 中的 `preview`（需用 `/v1/videos` 顶层字段 `preview`） |
| `lora`（0.5.23+）、`spectral`（0.5.23+）、`shots` / 顶层 `preview`（0.5.26+） | — |


### LoRA：启动加载与逐请求切换（0.5.23+）

从 **tela 0.5.23** 起，服务端重新开放了 HTTP 逐请求切换 `lora`。

- **启动时加载默认 LoRA**：

```bash
tela serve --checkpoint base.safetensors --lora distilled.safetensors:1.0
```

- **逐请求切换或清空**：在工具中传入 `lora="none"` 可清空启动时的默认 LoRA；如需在同一模型家族下替换成另一个 LoRA，请传列表 `lora=["none", "other.safetensors:1.0:branch"]`（因为同家族请求默认会沿用启动时的 `--lora`）。

格式 `<文件>:<强度>[:模式]`，强度如 1.0、0.5；模式默认 `fold`（烘焙进权重，0 运行时开销），可选 `branch`（独立分支）。多数 LoRA 不写模式即可；仅在需要独立分支、或覆盖 preset 自带的 fold LoRA 时才写 `:branch`（如 `anyflow2_...:1.0:branch`）。换 LoRA 后 steps / sampler 通常也要跟着调整。

### 视频的 steps / sampler

不同模型 / distiller 的 steps/sampler 必须配套，否则质量很差。对照表已写入 `tela_submit_video` 的 docstring，AI 通过 `tools/list` 即可读到：

| 模型 / Distiller            | steps | sampler | cfg                 |
| ------------------------- | ----- | ------- | ------------------- |
| AnyFlow 2.0 Ref2VA / T2VA | 4     | euler   | 1.0                 |
| Pika H3 Flex (Ref2VA)     | 6     | lcm     | 1.0                 |
| LightX2V Turbo (FL2VA)    | 8     | euler   | 1.0                 |
| FastH3 Omni               | 8     | euler   | 1.0                 |
| pi-H3 1.5                 | 4     | piflow  | 1.0                 |
| Viggle Remake Swap / Edit | 6     | euler   | 1.0                 |
| Base MiniMax-H3（未蒸馏）      | 25–32 | euler   | 1.0 或 4.5–5.0（必填 `prompt_neg`） |

`tela_submit_video` 提供 `steps` / `sampler` / `cfg`，按表配套传；拿不准就不传，让服务端按 checkpoint 自动推断最稳。多个 turbo LoRA 叠加会污染 schedule，切换 LoRA 时建议用 `lora=["none", "..."]` 避免叠加。

### 生图的 steps / sampler

**MiniMax-H3-Image (still)：6 steps / euler / cfg 1.0，但全部由 checkpoint 自动推断，不要手动传。**

tela 图像接口没有顶层 steps/sampler 字段，官方要求 omit `--steps` / `--sampler` / `--shift`，因此 `tela_generate_image` 刻意不提供这些参数——传了后端也不认。该对照写在生图工具的 docstring 中供 AI 参考。

---

## 环境变量

| 变量                                          | 默认                      | 说明                                         |
| ------------------------------------------- | ----------------------- | ------------------------------------------ |
| `TELA_BASE_URL`                             | `http://127.0.0.1:8765` | 后端地址                                       |
| `TELA_API_KEY` / `TELA_API_KEY_FILE`        | —                       | **必填**，后端 API Key                          |
| `TELA_API_KEY_HEADER`                       | `authorization`         | `authorization`（Bearer）或 `x-api-key`       |
| `TELA_TIMEOUT`                              | `300`                   | TELA HTTP 超时秒数                            |
| `TELA_OUTPUT_DIR`                           | `./outputs`             | 生成文件落盘目录                                   |
| `AUDIOCPP_BASE_URL`                         | `http://127.0.0.1:18180` | audio.cpp TTS 本地服务地址                     |
| `AUDIOCPP_TIMEOUT`                          | `300`                   | audio.cpp HTTP 超时秒数                        |
| `MCP_TRANSPORT`                             | `stdio`                 | `stdio` / `streamable-http`                |
| `MCP_HOST` / `MCP_PORT`                     | `127.0.0.1` / `8000`    | HTTP 监听，默认仅本地回环（配合 cloudflared）            |
| `MCP_AUTH_TOKEN` / `MCP_AUTH_TOKEN_FILE`    | —                       | HTTP 模式入站 token，多个逗号分隔                     |
| `MCP_REQUIRE_AUTH`                          | `auto`                  | HTTP 默认开、stdio 不适用；可 `false` 关闭入站          |
| `MCP_PUBLIC_PATHS`                          | `/healthz,/mcp/health`  | 入站认证白名单                                    |
| `MCP_ALLOWED_HOSTS` / `MCP_ALLOWED_ORIGINS` | —                       | Host 白名单，留空则关闭 DNS rebinding 防护；固定域名隧道需配此项 |

---

## 项目结构

```
tela-mcp/
├── src/tela_mcp/
│   ├── __init__.py      版本号
│   ├── __main__.py      CLI 入口（stdio / streamable-http）
│   ├── config.py        配置与密钥解析（强制出站认证）
│   ├── auth_core.py     认证纯函数（Bearer 解析 / 常量时间比较 / 出站 header）
│   ├── auth.py          Starlette Bearer 中间件
│   ├── util.py          纯工具函数（base64 / data item / 参数过滤 / 媒体上传）
│   ├── tela_client.py   TELA HTTP API 客户端
│   ├── audio_client.py  audio.cpp TTS HTTP API 客户端
│   └── server.py        FastMCP tools（含给 AI 看的 docstring）
├── tests/
│   ├── test_auth.py     认证与强制配置单测
│   └── test_util.py     工具函数单测
├── cloudflared/
│   ├── README.md        本地 MCP 通过隧道暴露的两种方案
│   └── config.yml.example  Named Tunnel 配置模板
├── .env.example         配置模板
├── pyproject.toml       项目定义与依赖
└── LICENSE              MIT 许可证
```

---

## 许可证

本项目采用 [MIT License](LICENSE)，可自由使用、复制、修改、合并、发布、分发、再许可及出售，唯一条件是保留版权声明与许可声明。软件按「原样」提供，不作任何明示或暗示的担保。

详见 [LICENSE](LICENSE) 文件。

---

## 相关链接

- [tela — C++ / CUDA 推理引擎](https://github.com/sfumato-ai/tela)
- [tela serve 文档](https://github.com/sfumato-ai/tela/blob/main/skills/tela/tasks/serve.md)
- [cloudflared 部署指南](cloudflared/README.md)
- [Model Context Protocol](https://modelcontextprotocol.io/)
