# 资讯后台管理系统（v1.5.1）

轻量级自托管 Debian Docker 服务，专为 **本地采集生产 + Debian VPS 接收、一键翻译、在线编辑与微信草稿箱管理** 架构打造，直接拉取预构建镜像运行，无需在服务器本地编译。

## 核心特性

- **零付费 AI API / 零模型 SDK**：容器内仅运行 FastAPI + SQLite（WAL 模式）+ `httpx`，绝不调用任何大模型 API。
- **v1.5.1 核心升级**：
  - **已推文章去重与槽位查询接口（`GET /api/sync/published`）**：同步客户端采集前可拉取服务端已发布标题、来源 URL 与当日已占篇次列表（`next_slot`），避免额外或重跑批次重复选题/推旧稿；
  - **严格 3 天自动清理**：`data_retain_days` 与 `backup_retain_count` 默认统一收紧为 `3`，按显式 `YYYY-MM-DD` 日期前缀清理超过 3 天的过期缓存、文章目录与数据库历史记录。
- **v1.5.0 核心特性**：
  - **HTTPS Bearer-Token 同步接口（`GET /api/sync/status`、`POST /api/sync/articles/{date}`）**：通过 `.env` 配置专用 `SYNC_TOKEN`，支持 Windows 端经 HTTPS 直接安全上传文章 6 文件及元数据并触发入库与草稿推送，无需依赖 SSH/SFTP；`SYNC_TOKEN` 与后台管理员会话权限严格隔离。
- **v1.4.0 核心特性**：
  - **文章推送前在线编辑（`PUT /api/articles/{date}`）**：支持在线修改标题、副标题、分类、作者与 Markdown 正文，使用纯标准库渲染并经白名单清洗为微信兼容 HTML，原子落盘后自动刷新为可重推状态；
  - **资讯批量操作（`POST /api/news/batch`）**：支持按勾选 ID 或按当前筛选条件批量忽略、恢复候选或清理资讯；
  - **微信永久素材跨推送复用**：跨草稿推送自动复用有效的 `thumb_media_id` 保护永久素材配额；当素材失效（`40007`）且本地已清图时自动补生封面并重传；
  - **安全加固与非 root 运行**：反向代理可信 IP 提取、登录限流表 LRU 封顶（`MAX_TRACKED_IPS=1024`）、写请求 CSRF Origin/Referer 同源校验、原文抓取 DNS 重绑定防护、单篇翻译通道断路器、全路由异步 I/O 卸载，以及基于 UID/GID `10001` 的非 root Docker 容器与内置 `HEALTHCHECK`。
- **资讯一键翻译推送**：
  - 支持一键将外文资讯自动翻译为结构化中文文章（免费公共翻译接口并发处理 + 离线降级兜底），自动抓取原文核心段落；
  - 纯 Python 标准库生成标准 `1280x720` PNG 封面图，原子分配当日可用槽位 `YYYY-MM-DD-NN` 并推送至微信公众号草稿箱（`draft_only`）。
- **文章管理 & 发布记录联动清理**：
  - 「文章管理」支持单条删除、勾选批量清理与一键清空，同步删除 SQLite 记录与 `/data/articles/`、`/data/incoming/` 下的全部本地文件及缓存；
  - 「发布记录」支持单条删除、勾选批量清理与一键清空，删除发布记录时自动级联删除对应文章记录及其本地图片/缓存。
- **开箱即用免本地编译**：默认直接拉取 `bbplin/ai-media-server:latest`（也可选通过 `.env` 的 `AI_MEDIA_IMAGE` 切换为 GHCR 镜像 `ghcr.io/yellowdking/ai-media-docker:latest`），`docker compose pull && docker compose up -d && docker image prune -f` 即可一键升级。
- **严格草稿箱模式（`draft_only`）**：微信公众号接口仅上传永久封面素材与草稿箱（`draft/add`），**严禁自动群发**。
- **独立登录页 + HMAC-SHA256 Cookie 会话认证**：
  - 提供独立中文登录页与 `HttpOnly` + `SameSite=Lax` 的 `ai_media_session` Cookie，支持每 IP 滑窗防爆破限流与 HTTP Basic Auth；
  - 仅绑定宿主机回环 `127.0.0.1:8088:8000`，公网经由 Nginx Proxy Manager 反代 `http://ai-media-server:8000`；`app_secret` 脱敏返回。
- **小硬盘友好（推完自动清图 + 3 天自动清理）**：
  - 真实推送微信草稿成功后**自动清理**该篇文章的本地图片文件及 `incoming/` 缓存并记录释放空间；
  - 后台每小时自动检查并清理超过保留天数（默认 **3 天**）的 `incoming/`、`articles/` 及历史 SQLite 记录，备份默认保留最新 **3 份**。

---

## 一键部署到新 Debian 服务器（`/opt/ai-media/`）

```bash
# 1. 克隆到 /opt/ai-media（严禁放 /root）
git clone https://github.com/yellowdking/ai-media-docker.git /opt/ai-media
cd /opt/ai-media

# 2. 准备目录（非 root 容器 UID/GID 10001）与随机后台密码（chmod 600）
mkdir -p /opt/ai-media/data/{articles,incoming,backups,logs}
chown -R 10001:10001 /opt/ai-media/data
PW=$(python3 -c 'import secrets; print(secrets.token_urlsafe(16))')
SECRET=$(python3 -c 'import secrets; print(secrets.token_hex(24))')
SYNC_TOK=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
printf 'ADMIN_USER=admin\nADMIN_PASSWORD=%s\nSESSION_SECRET=%s\nSYNC_TOKEN=%s\n' "$PW" "$SECRET" "$SYNC_TOK" > .env
# 如需改用 GHCR 镜像，可追加：
# echo 'AI_MEDIA_IMAGE=ghcr.io/yellowdking/ai-media-docker:latest' >> .env
chmod 600 .env
cat .env

# 3. 如尚未创建 npm-network，先创建外部网络
docker network inspect npm-network >/dev/null 2>&1 || docker network create npm-network

# 4. 直接拉取镜像并启动（无需本地编译）
docker compose pull && docker compose up -d

# 5. 验证健康状态
curl -sf http://127.0.0.1:8088/health
```

### 手动 / CI 升级镜像

发布新 Release 并完成镜像构建后，在宿主机 `/opt/ai-media/` 执行以下命令拉取新镜像并重建容器（首次从旧版 root 容器升级时请确认宿主机数据目录属主为 `10001:10001`）：

```bash
cd /opt/ai-media && chown -R 10001:10001 /opt/ai-media/data && docker compose pull && docker compose up -d && docker image prune -f
```

### Nginx Proxy Manager 反代配置

- **Scheme**：`http`
- **Forward Hostname / IP**：`ai-media-server`
- **Forward Port**：`8000`
- 建议开启 SSL（HTTPS），并在微信公众平台将新服务器静态出口 IP 加入 **IP 白名单**。
