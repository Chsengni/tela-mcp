# tela-mcp

把 [tela](https://github.com/sfumato-ai/tela) 的 `tela serve` HTTP API 封装成 MCP tools。

**调用后端强制认证**——不会发出匿名请求。支持 Bearer 或 x-api-key 两种认证头。

```
MCP 客户端
   │  [仅 HTTP 模式] Authorization: Bearer <MCP_AUTH_TOKEN>   ← 入站认证
   ▼
tela-mcp (FastMCP)
   │  Authorization: Bearer <TELA_API_KEY>  ← 出站认证（必填）
   │  或 x-api-key: <TELA_API_KEY>
   ▼
tela serve  →  C++ / CUDA 推理
```

## 目录

- [快速开始](#快速开始)
- [客户端配置](#客户端配置)
- [通过 cloudflared 暴露服务](#通过-cloudflared-暴露服务)
- [工具列表](#工具列表)
- [认证](#认证)
- [图片上传](#图片上传)
- [模型切换与 LoRA](#模型切换与-lora)
- [环境变量](#环境变量)
- [目录结构](#目录结构)
- [测试](#测试)

---

## 快速开始

### 1. 启动 tela serve 并设 key

二选一，不要混用 `TELA_API_KEY` 和 `--api-key-file`（tela 的 `resolve_key()` 二者互斥，文件优先）：

```bash
# 方式 A：环境变量（简单）
TELA_API_KEY=your-secret tela serve --listen 127.0.0.1:8765

# 方式 B：密钥文件（推荐，密钥不进 ps/history）
echo -n your-secret > /etc/tela/api.key && chmod 600 /etc/tela/api.key
tela serve --listen 127.0.0.1:8765 --api-key-file /etc/tela/api.key
```

验证 key 生效：

```bash
curl -fsS http://127.0.0.1:8765/v1/models -H "Authorization: Bearer your-secret"
```

### 2. 配置 MCP

```bash
cp .env.example .env
# 编辑 .env，必填 TELA_API_KEY
```

### 3. 运行

```bash
pip install -e .        # 依赖由你决定何时安装；本次交付未执行
tela-mcp                # 默认 stdio
# 或
tela-mcp --transport streamable-http --port 8000
```

---

## 客户端配置

**stdio（本地，Claude Desktop / Cursor 等）**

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

**streamable-http（远程）**

```json
{
  "mcpServers": {
    "tela": {
      "url": "http://your-host:8000/mcp",
      "headers": { "Authorization": "Bearer <MCP_AUTH_TOKEN>" }
    }
  }
}
```

入站 token 由服务端生成并发给用户，客户端只负责持有和填写；服务端把多个 token 逗号分隔配在 `MCP_AUTH_TOKEN`（详见[认证](#认证)）。

`streamable-http` 模式下 MCP 默认只监听 `127.0.0.1`，不绑定 `0.0.0.0`。上面的 `your-host`
如果是公网机器，推荐用 cloudflared 隧道暴露而不是直接开放端口，见下一节。

---

## 通过 cloudflared 暴露服务

MCP 只监听 `127.0.0.1:8000`，由 cloudflared 从本机主动建立出站隧道，把公网 HTTPS
请求转发到本地端口。防火墙无需放行任何入站端口，Bearer 认证照常生效。

```bash
# 临时隧道（测试用，域名随机、重启即变）
cloudflared tunnel --url http://127.0.0.1:8000
# 输出形如 https://abcd-efgh.trycloudflare.com
```

固定域名（Named Tunnel）、系统服务、Host 白名单等完整步骤见
[cloudflared/README.md](cloudflared/README.md)。客户端只需把 `url` 换成隧道地址：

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

---

## 工具列表

| 工具                                    | 说明                      |
| ------------------------------------- | ----------------------- |
| `tela_health`                         | 探活、GPU/显存状态（免认证端点）      |
| `tela_config_info`                    | 配置摘要，密钥脱敏，排查认证问题        |
| `tela_list_models` / `tela_get_model` | 列出/查看 checkpoint        |
| `tela_generate_image`                 | 文生图，默认落盘返回路径，可返回 base64 |
| `tela_edit_image`                     | 参考图编辑 / 局部重绘            |
| `tela_submit_video`                   | 提交异步视频任务                |
| `tela_get_video`                      | 轮询任务状态                  |
| `tela_download_video`                 | 下载完成的 mp4 到本地           |
| `tela_delete_video`                   | 删除任务与临时文件               |
| `tela_free`                           | 卸载显存权重，不停止服务            |

每个工具的 docstring 就是 AI 看到的 API 文档（MCP `tools/list` 会把 docstring 作为 description 返回）。要改 AI 对参数的理解，改 docstring 即可。

---

## 认证

### 出站：MCP → tela（强制）

| 场景         | 配置                                                     | 实际发出的头                      |
| ---------- | ------------------------------------------------------ | --------------------------- |
| Bearer（默认） | `TELA_API_KEY=xxx`，`TELA_API_KEY_HEADER=authorization` | `Authorization: Bearer xxx` |
| x-api-key  | `TELA_API_KEY=xxx`，`TELA_API_KEY_HEADER=x-api-key`     | `x-api-key: xxx`            |
| 未配 key     | —                                                      | **启动即失败**，绝不匿名调用后端          |

密钥支持 inline 或 `*_FILE` 文件（推荐文件方式，避免进 `ps`/shell history），读取时拒绝 CR/LF 注入。

注意：tela 服务端**只支持单个 API Key**（`auth.h` 的 `resolve_key()` 返回单个 string），所有 MCP 请求共用这一个。但这个 key 对客户端不可见——客户端只拿 MCP 的入站 token。

### 入站：客户端 → MCP（HTTP 模式）

- `stdio`：无 HTTP 层，不适用；靠系统账户权限控制谁能起进程
- `streamable-http`：默认要求 `Authorization: Bearer <MCP_AUTH_TOKEN>`
- 多个 token 逗号分隔可轮换；常量时间比较，防时序侧信道
- `MCP_REQUIRE_AUTH=false` 可关闭入站认证（**不影响**出站强制认证）

当前入站只回答"token 在不在白名单里"，不绑定用户身份、不记录谁调用了什么。要可审计需自行扩展 token→用户映射。

---

## 图片上传

`tela_edit_image` / `tela_submit_video` 的 `images`、`mask`、`refs` 支持四种输入，自动识别：

| 你传什么                        | MCP 怎么处理                           | 适用场景                  |
| --------------------------- | ---------------------------------- | --------------------- |
| 本机文件路径，如 `C:\img\face.png`  | **MCP 读文件 → 转 data URI → 发给 tela** | 最常用，MCP 与 tela 不同机也能用 |
| `data:image/png;base64,...` | 原样透传                               | 已有内联数据                |
| 纯 base64 字符串                | 原样透传                               | 上游已编码好                |
| tela 机器上的路径（本机不存在）          | 原样透传，由 tela 解析                     | 同机且文件在 tela 侧         |

路径可带 tela 修饰后缀（如 `sheet.png:0.92mp`、`clip.mp4:w768`），会随 data URI 一起发送。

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

- 路径是**跑 MCP 这台机器上的**，不是 tela 服务器的——MCP 负责读文件并内联上传
- 单文件默认上限 **64 MB**（`util.media_payload` 的 `max_bytes`），超出报错
- 生成结果默认落盘到 `TELA_OUTPUT_DIR` 并返回路径，不把大 base64 塞回对话
- tela 没有独立的上传接口，图片是随生成请求一起传的；同一张图反复用每次都要重新传

---

## 模型切换与 LoRA

每次请求从服务端启动参数重置后再套本次覆盖，逐请求控制，互不干扰。

### 切换模型

```json
{
  "prompt": "Overcast architectural photo of a quiet canal at dawn",
  "model": "still-int4.safetensors",
  "size": "3552x4736",
  "seed": 10
}
```

- 可用名字用 `tela_list_models` 查（读 `GET /v1/models`）
- 不填则用服务端启动默认值
- 权重是热的：同系列连续调用无显存漂移；跨系列会重新加载权重
- 跨系列切换时，启动阶段别固定 `--sampler` / `--knots`，让 tela 按 checkpoint 自动推断 schedule

### 量化版本怎么选

**量化版本编码在 checkpoint 文件名里**，不是单独的"版本"参数——传哪个模型名就是哪个精度：

| 文件名后缀 | 精度 | 适用硬件 |
|---|---|---|
| `-int4.safetensors` | INT4 / W4A8，11.8GB | 通用（RTX 30/40/50） |
| `-nvfp4.safetensors` | NVFP4，12.83GB | 仅 Blackwell（RTX 50 / PRO 6000） |
| `_int8.safetensors` | INT8，21GB | 通用，质量最高、显存最多 |
| `_bf16.safetensors` | BF16 | LoRA/编码器用得多 |

DiT / text / attn 的实际精度**默认自动推断**（`dit` 按 checkpoint、`text=auto` 按硬件、`attn` 按架构），通常不用手动指定。例：传 `model="minimax-h3-ref2va-int4.safetensors"` 就是 INT4 版，无需再传任何精度参数。

只有特殊场景才需要覆盖精度，例如装了 4bit 权重但想要全 INT8 质量：

```bash
# 在 tela serve 启动时加（逐请求改不了）
tela serve --checkpoint model-int4.safetensors --quant dit=int8 --quant text=int8 ...
```

**硬件红线**（传错直接被拒）：

| GPU | DiT 可用 | 禁止 |
|---|---|---|
| RTX 30 (Ampere sm_86) | w4a8 / int8 | nvfp4, nvfp4a8, attn=fp4 |
| RTX 40 (Ada sm_89) | w4a8 / int8 | 同上 |
| RTX 50 (Blackwell sm_120) | nvfp4（最快）/ nvfp4a8 / w4a8 / int8 | dit=w4a4, vae-video-dec=int4 |

**重要**：`quant`、`vram-budget`、`ram-budget`、`spill-dir`、`device` 这些在 tela 里标记为 `HttpPolicy::deny`——**只能通过启动参数设置，不能放进 MCP 工具的 `options` 逐请求传**，传了会被后端拒绝。能逐请求传的相关参数见下表：

| 可逐请求（options） | 只能启动设 |
|---|---|
| `spark`, `spark-topk`, `spark-warmup` | `vram-budget`, `ram-budget`, `spill-dir` |
| `step-cache`, `step-cache-thresh` | `quant`, `gpu-limit`, `cuda-graph` |
| `cfg`, `sampler`, `steps`, `denoise`, `megapixels` | `reset`, `device`, `models`, `preset`, `lora` |

### 指定 LoRA

三个生成/编辑工具都支持 `lora` 参数：

```json
{ "prompt": "...", "lora": "none", "model": "still-int4.safetensors" }
```

```json
{ "prompt": "...", "lora": "distilled-lora.safetensors:1.0" }
```

- `"none"` → 清除启动 `--lora`，用 base 模型
- `"<文件>:<强度>"` → 指定新 LoRA（格式同 tela 的 `--lora`），强度如 1.0、0.5
- 不填 → 沿用启动配置
- **`:branch` 不是必需的**：完整格式是 `<文件>:<强度>[:<模式>]`，模式默认 `fold`（烘焙进权重，0 运行时开销），可选 `branch`（独立分支）。多数 LoRA 不写即可；仅当需要保留独立分支、或覆盖 preset 自带的 fold LoRA 时才写 `:branch`（如 `anyflow2_...:1.0:branch`）
- tela 的坑：启动 `--lora` 在同系列调用里持续生效，换新 LoRA 必须**先** `lora=none` **再** `lora=新LoRA`。本项目 `apply_lora()` 已自动按此顺序插入，也兼容你自己写在 `options` 里的 `lora=`

全局默认 LoRA 仍需服务端设置，逐请求参数只影响当次调用：

```bash
tela serve --checkpoint base.safetensors --lora distilled.safetensors:1.0
```

### 视频的 steps / sampler 怎么配

换 LoRA 时 steps/sampler 必须配套，否则质量很差。AI 看不到 tela 官方文档，所以视频对照表已写进 `tela_submit_video` 的 docstring，AI 通过 `tools/list` 可读到：

| 模型 / Distiller            | steps | sampler | cfg              |
| ------------------------- | ----- | ------- | ---------------- |
| AnyFlow 2.0 Ref2VA / T2VA | 4     | euler   | 1.0              |
| Pika H3 Flex (Ref2VA)     | 6     | lcm     | 1.0              |
| LightX2V Turbo (FL2VA)    | 8     | euler   | 1.0              |
| FastH3 Omni               | 8     | euler   | 1.0              |
| pi-H3 1.5                 | 4     | piflow  | 1.0              |
| Viggle Remake Swap / Edit | 6     | euler   | 1.0              |
| Base MiniMax-H3（未蒸馏）      | 25–32 | euler   | 1.0 或 4.5–5.0    |

`tela_submit_video` 提供 `steps` / `sampler` / `cfg`，按表配套传；拿不准就不传，让服务端按 checkpoint 自动推断最稳。

多个 turbo LoRA 叠加会污染 schedule，切之前用 `lora="none"` 清掉（本项目的 lora 参数已自动处理）。

### 生图的 steps / sampler

**MiniMax-H3-Image (still)：6 steps / euler / cfg 1.0，但全部由 checkpoint 自动推断，不要手动传。**

tela 图像接口没有顶层 steps/sampler 字段，官方要求 omit `--steps` / `--sampler` / `--shift`，所以 `tela_generate_image` 刻意不提供这些参数——传了后端也不认。这张配置对照写在生图工具的 docstring 里，供 AI 参考。

---

## 环境变量

| 变量                                       | 默认                      | 说明                                   |
| ---------------------------------------- | ----------------------- | ------------------------------------ |
| `TELA_BASE_URL`                          | `http://127.0.0.1:8765` | 后端地址                                 |
| `TELA_API_KEY` / `TELA_API_KEY_FILE`     | —                       | **必填**，后端 API Key                    |
| `TELA_API_KEY_HEADER`                    | `authorization`         | `authorization`（Bearer）或 `x-api-key` |
| `TELA_TIMEOUT`                           | `300`                   | HTTP 超时秒数                            |
| `TELA_OUTPUT_DIR`                        | `./outputs`             | 生成文件落盘目录                             |
| `MCP_TRANSPORT`                          | `stdio`                 | `stdio` / `streamable-http`          |
| `MCP_HOST` / `MCP_PORT`                  | `127.0.0.1` / `8000`    | HTTP 监听，默认仅本地回环（配合 cloudflared 用）      |
| `MCP_AUTH_TOKEN` / `MCP_AUTH_TOKEN_FILE` | —                       | HTTP 模式入站 token，多个逗号分隔               |
| `MCP_REQUIRE_AUTH`                       | `auto`                  | HTTP 默认开、stdio 不适用；可 `false` 关闭入站    |
| `MCP_PUBLIC_PATHS`                       | `/healthz,/mcp/health`  | 入站认证白名单                              |
| `MCP_ALLOWED_HOSTS` / `MCP_ALLOWED_ORIGINS` | —                    | Host 白名单，留空则关闭 DNS rebinding 防护；隧道域名需配此项 |

---

## 目录结构

```
src/tela_mcp/
  __init__.py    版本号
  __main__.py    CLI 入口（stdio / streamable-http）
  config.py      配置与密钥解析（强制出站认证）
  auth_core.py   认证纯函数（extract_bearer / compare_digest / 出站 header）
  auth.py        Starlette Bearer 中间件
  util.py        纯工具函数（base64 / data item / 参数过滤 / LoRA 顺序 / 媒体上传）
  tela_client.py tela HTTP API 客户端
  server.py      FastMCP tools（含给 AI 看的 docstring）

tests/
  test_auth.py   认证与强制配置单测
  test_util.py   工具函数单测

cloudflared/
  README.md            本地 MCP 通过隧道暴露的两种方案
  config.yml.example   Named Tunnel 配置模板
```

---

## 测试

不装依赖也能跑的单测（只覆盖纯逻辑）：

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```
