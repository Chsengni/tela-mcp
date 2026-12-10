# 用 cloudflared 暴露本地 MCP

`tela-mcp` 只监听 `127.0.0.1:8000`，不绑定 `0.0.0.0`、不向公网开放端口。
cloudflared 从本机主动向外建立一条加密隧道，把公网 HTTPS 流量转发到这个本地端口。
这样无需在防火墙放行任何入站端口，MCP 的 Bearer 认证也保持不变。

```
MCP 客户端 ──HTTPS──▶ Cloudflare 边缘 ──隧道──▶ cloudflared ──▶ 127.0.0.1:8000 ──▶ tela-mcp
```

前提：本机已按主 README 启动 `tela serve`（默认 `127.0.0.1:8765`）和
`tela-mcp --transport streamable-http`（监听 `127.0.0.1:8000`）。

## 方式 A：临时隧道（无需域名，适合测试）

安装 cloudflared（Debian/Ubuntu）：

```bash
curl -L --output cloudflared.deb \
  https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb
dpkg -i cloudflared.deb
```

启动（会分配一个随机的 `*.trycloudflare.com` 域名）：

```bash
cloudflared tunnel --url http://127.0.0.1:8000
```

终端会打印类似 `https://abcd-efgh.trycloudflare.com` 的地址，客户端配置里用：

```json
{
  "mcpServers": {
    "tela": {
      "url": "https://abcd-efgh.trycloudflare.com/mcp",
      "headers": { "Authorization": "Bearer <MCP_AUTH_TOKEN>" }
    }
  }
}
```

注意：临时隧道进程结束域名即失效，重启后 URL 会变。

## 方式 B：固定域名隧道（Named Tunnel，适合长期使用）

需要有一个已接入 Cloudflare 的域名。

### 1. 登录并创建隧道

```bash
cloudflared tunnel login
cloudflared tunnel create tela-mcp
# 记下输出的 <TUNNEL_UUID>
```

凭据文件默认在 `~/.cloudflared/<TUNNEL_UUID>.json`。

### 2. 配置

```bash
cd tela-mcp/cloudflared
cp config.yml.example config.yml
# 编辑 config.yml：填入 <TUNNEL_UUID>、凭据路径、你的域名
```

示例：

```yaml
tunnel: 01234567-89ab-cdef-0123-456789abcdef
credentials-file: /root/.cloudflared/01234567-89ab-cdef-0123-456789abcdef.json

ingress:
  - hostname: mcp.example.com
    service: http://127.0.0.1:8000
  - service: http_status:404
```

### 3. 绑定 DNS 并启动

```bash
cloudflared tunnel route dns tela-mcp mcp.example.com
cloudflared tunnel --config cloudflared/config.yml run
```

客户端配置：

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

### 4. 做成系统服务（可选）

```ini
# /etc/systemd/system/cloudflared-tela.service
[Unit]
Description=Cloudflare Tunnel for tela-mcp
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/local/bin/cloudflared tunnel --config /opt/tela-mcp/cloudflared/config.yml run
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
systemctl daemon-reload
systemctl enable --now cloudflared-tela
systemctl status cloudflared-tela
```

## 关于 Host 校验

cloudflared 会把请求的 Host 头改成隧道域名（如 `mcp.example.com`）。
`tela-mcp` 默认关闭 DNS rebinding 防护（入站已有 Bearer token），因此隧道域名不会被
`421 Invalid Host header` 拦。

如果出于安全考虑要开启 Host 白名单，把隧道域名加进去：

```bash
MCP_ALLOWED_HOSTS=mcp.example.com:443
# 或在 .env 中：MCP_ALLOWED_HOSTS=mcp.example.com:443
```

临时隧道的 `*.trycloudflare.com` 域名每次都变，不适合配固定白名单。

## 端口与防火墙

- `tela-mcp`：`MCP_HOST=127.0.0.1`、`MCP_PORT=8000`，仅本地回环。
- `tela serve`：`127.0.0.1:8765`，仅本地回环。
- 防火墙不需放行 8000 / 8765；cloudflared 主动出站连接 Cloudflare。
