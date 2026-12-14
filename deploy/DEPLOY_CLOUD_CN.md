# 云服务器部署指南（低内存 Linux VPS + Cloudflare Tunnel 版）

本指南适用于低内存 Linux 云服务器（如 2–4 GiB RAM、Python 3.12+、无需开放公网 80/443 端口、可与同机其他高内存服务共存）。  
系统 **0 第三方 Python 依赖**，不需要 `pip install`、不需要 Docker、也不需要 Nginx。

---

## 一、同步代码到服务器

将仓库克隆或通过 `scp`/`rsync` 上传到服务器目标目录（示例路径 `/opt/harness`）：
```bash
# 示例（请按实际 SSH 端口、用户名与服务器地址替换）：
scp -r ./harness user@<SERVER_IP>:/opt/harness
```

---

## 二、在服务器上生成 MCP 密钥并配置出口代理（在服务器执行）

1. 进入目录并生成一套随机高强度密钥：
   ```bash
   cd /opt/harness
   python3 -m modules.mcp_server init-auth
   ```
   把输出的那 4 行（`MCP_API_TOKEN`、`MCP_OAUTH_CLIENT_ID`、`MCP_OAUTH_CLIENT_SECRET`、`MCP_OWNER_PASSWORD`）追加到 `/opt/harness/.env`。

2. **中国内地出站网络检查**：
   测试服务器能否直接访问 SEC 与 Google Gemini：
   ```bash
   curl -I https://data.sec.gov/api/xbrl/companyfacts/CIK0001045810.json -A "USValueResearchDB test@example.com"
   ```
   若国内直连超时，打开 `/opt/harness/.env` 第 8 节，取消注释并填写你的本地出站代理端口（示例 `7890`）：
   ```ini
   HTTP_PROXY=http://127.0.0.1:7890
   HTTPS_PROXY=http://127.0.0.1:7890
   NO_PROXY=127.0.0.1,localhost
   ```

---

## 三、启动带内存护栏的 MCP 后台服务

```bash
cp /opt/harness/deploy/harness-mcp.service /etc/systemd/system/harness-mcp.service
# 如项目路径或用户不是 /opt/harness 与 root，先编辑后再加载
systemctl daemon-reload
systemctl enable --now harness-mcp
systemctl status harness-mcp
curl http://127.0.0.1:28080/health
```
正常应返回：`{"status": "ok", "service": "harness-mcp"}`。此时常驻内存仅约 **30–40 MB**。

---

## 四、获取公网 `https://` 地址（无域名 & 免备案 80/443）

因为国内服务器不开 `80/443`，推荐使用单二进制工具 **`cloudflared`**（内存仅 ~30 MB，出站连 Cloudflare，不需要在防火墙开任何入站端口）：

### 方式 A：先零成本 1 分钟跑通联调（Quick Tunnel，无需域名）
```bash
# 下载单二进制 cloudflared（amd64）
curl -L https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 -o /usr/local/bin/cloudflared
chmod +x /usr/local/bin/cloudflared

# 一键映射本地 28080 端口（如果出口需代理可按环境走代理，或用屏幕后台运行）
cloudflared tunnel --url http://127.0.0.1:28080
```
终端会吐出一个临时 `https://xxxx-xxxx.trycloudflare.com`。  
*(注：临时域名每次重启会变，仅用于验证联调；长期稳定使用建议看下方方式 B。)*

### 方式 B：长期稳定方案（约 ¥6–15/年域名 + Cloudflare Named Tunnel）
1. 买一个最便宜的 `.xyz` / `.top` 域名，免费托管 DNS 到 Cloudflare。
2. 在 Cloudflare Zero Trust 创建一条 Tunnel，Public Hostname 填 `mcp.你的域名.xyz`，Service 指向 `HTTP://127.0.0.1:28080`。
3. 把 `MCP_PUBLIC_BASE_URL=https://mcp.你的域名.xyz` 写入 `/opt/harness/.env` 并 `systemctl restart harness-mcp`。

---

## 五、接入 Gemini 网页端 & Antigravity

### 1. 支持远程 OAuth 2.1 的 Web MCP 客户端（如消费级 Gemini 网页端）
打开「连接到 MCP 服务器」弹窗：
- **MCP 服务器网址**：`https://<你的公网域名>/mcp`
- 展开「其他设置」：
  - **客户端 ID**：填 `.env` 里的 `MCP_OAUTH_CLIENT_ID`
  - **客户端密钥**：填 `.env` 里的 `MCP_OAUTH_CLIENT_SECRET`
- 点击「下一步」，页面会跳转到 `https://<你的公网域名>/oauth/authorize`，输入 `.env` 里的 `MCP_OWNER_PASSWORD` 点「确认授权连接」即可。

### 2. 本机 / 云端 Antigravity（不经过网页端时更推荐直接用）
在 Antigravity MCP 配置中挂载本地 `stdio` 模式（零端口、零公网暴露）：
```json
{
  "mcpServers": {
    "harness-investment-db": {
      "command": "python",
      "args": ["-m", "modules.mcp_server", "stdio"],
      "cwd": "/path/to/harness"
    }
  }
}
```
（或通过 HTTPS + Header `Authorization: Bearer <MCP_API_TOKEN>` 接入远程端点。）
