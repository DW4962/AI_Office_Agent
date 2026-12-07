# AI Office Agent Docker 部署指南

本项目镜像为**单容器**形态：前端由 Node 构建成静态文件，后端由 uvicorn 同时提供 `/api` 接口与前端页面，无需额外 nginx。

- 基础镜像：`node:20-alpine`（构建）+ `python:3.11-slim`（运行）
- 容器内监听：`0.0.0.0:8000`
- 数据目录：`/app/data`（SQLite 业务库、Agent checkpoint、日志、上传文件、成果文件）
- 前端静态目录：`/app/frontend/dist`（由 `FRONTEND_DIST` 环境变量指定）

---

## 一、本地构建与验证

### 1. 前置条件

- Docker Desktop（Windows/macOS）或 Docker Engine（Linux），版本 20.10+
- 首次构建需要访问 npm 与 pip 源；Dockerfile 中 pip 默认走阿里云镜像

### 2. 构建镜像

在项目根目录（与 `Dockerfile` 同级）执行：

```bash
docker build -t ai-office-agent:latest .
```

如需换 pip 源：

```bash
docker build --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple -t ai-office-agent:latest .
```

> 依赖清单已固定版本并挂载了 pip 缓存，中断后重新构建会显示 `Using cached`，不会重复下载。

### 3. 启动容器

Linux/macOS：

```bash
docker run -d --name ai-office-agent \
  -p 8000:8000 \
  -v $(pwd)/data:/app/data \
  --env-file backend/.env \
  ai-office-agent:latest
```

Windows PowerShell：

```powershell
docker run -d --name ai-office-agent `
  -p 8000:8000 `
  -v D:\data\ai-office:/app/data `
  --env-file .\backend\.env `
  ai-office-agent:latest
```

参数说明：

| 参数 | 作用 |
| --- | --- |
| `-d` | 后台运行 |
| `--name` | 容器名，便于后续操作 |
| `-p 8000:8000` | 宿主端口:容器端口，**漏了就无法通过本机/公网访问** |
| `-v ...:/app/data` | 数据持久化，重建容器不丢数据 |
| `--env-file` | 注入模型 Key 等配置，不要把密钥写进镜像 |
| `--restart unless-stopped` | 开机/崩溃自动拉起（生产建议加） |

### 4. 验证

```bash
docker ps                                  # Ports 应显示 0.0.0.0:8000->8000/tcp
curl http://127.0.0.1:8000/health          # {"status":"ok",...}
curl -I http://127.0.0.1:8000/             # 200，text/html
docker logs -f ai-office-agent             # 查看启动日志
```

浏览器打开 `http://127.0.0.1:8000/` 应能看到前端页面；`http://127.0.0.1:8000/health` 返回运行模式与版本信息。

---

## 二、部署到 Linux 云服务器

### 1. 安装 Docker

```bash
curl -fsSL https://get.docker.com | sh
systemctl enable --now docker
docker version
```

### 2. 把镜像传到服务器

方式一：本地导出后上传（不需要服务器能访问外网构建）

```bash
# 本机
docker save ai-office-agent:latest -o ai-office.tar
scp ai-office.tar root@<服务器IP>:/root/

# 服务器
docker load -i /root/ai-office.tar
docker images
```

方式二：服务器上直接构建

```bash
git clone <仓库地址> && cd AI_Office_Agent
docker build -t ai-office-agent:latest .
```

方式三：推送到镜像仓库（阿里云 ACR / 腾讯云 TCR）后 `docker pull`，适合长期迭代。

### 3. 准备数据目录与环境变量

```bash
mkdir -p /data/ai-office
vi /data/ai-office/.env
chmod 600 /data/ai-office/.env
```

`.env` 示例：

```ini
# demo：不调用大模型，只生成演示文件；deepagents：真实调用 LLM
AGENT_MODE=deepagents

DEEPSEEK_API_KEY=sk-xxxxxxxx
DEEPSEEK_MODEL=deepseek-flash
DEEPSEEK_BASE_URL=https://api.deepseek.com

# 可选：配置后启用联网搜索工具
TAVILY_API_KEY=

# 单次任务上传总大小上限（MB）
MAX_UPLOAD_MB=20

# 日志级别
LOG_LEVEL=INFO
```

### 4. 启动

```bash
docker run -d --name ai-office-agent \
  --restart unless-stopped \
  -p 80:8000 \
  -v /data/ai-office:/app/data \
  --env-file /data/ai-office/.env \
  ai-office-agent:latest
```

用 `-p 80:8000` 后访问地址就是 `http://<公网IP>`，不用带端口号。

### 5. 放行端口

- 云控制台**安全组**：入方向放行 TCP 80（或 8000）
- 服务器防火墙（如启用 ufw）：

```bash
ufw allow 80/tcp
```

### 6. 验证

```bash
curl http://127.0.0.1/health
curl -I http://<公网IP>/
docker logs --tail 100 ai-office-agent
```

---

## 三、域名与 HTTPS（可选）

大陆服务器绑定域名前需要完成 ICP 备案；未备案时先用 `http://公网IP` 访问。

### 使用 Caddy（自动申请证书，推荐）

```bash
apt install -y caddy
```

`/etc/caddy/Caddyfile`：

```
office.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

```bash
systemctl reload caddy
```

### 使用 Nginx（注意 SSE 与上传）

```nginx
server {
    listen 80;
    server_name office.example.com;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;

        proxy_buffering off;          # 关键：关闭缓冲，保证 SSE 实时事件推送
        proxy_read_timeout 3600s;     # 事件流长连接
        client_max_body_size 30m;     # 文件上传（应用默认上限 20MB）
    }
}
```

---

## 四、常用运维命令

```bash
docker ps -a                          # 查看容器状态
docker logs -f ai-office-agent        # 实时日志
docker restart ai-office-agent        # 重启
docker stop ai-office-agent           # 停止
docker rm -f ai-office-agent          # 删除容器（数据在挂载卷里，不受影响）
docker exec -it ai-office-agent sh    # 进入容器
```

更新版本：

```bash
docker build -t ai-office-agent:latest .   # 或 docker load/pull 新镜像
docker rm -f ai-office-agent
# 重新执行 docker run ...（参数保持不变）
```

备份数据：

```bash
tar -czf ai-office-backup-$(date +%F).tar.gz /data/ai-office
```

---

## 五、docker compose（可选）

在项目根目录创建 `compose.yaml`：

```yaml
services:
  ai-office-agent:
    image: ai-office-agent:latest
    container_name: ai-office-agent
    restart: unless-stopped
    ports:
      - "80:8000"
    volumes:
      - /data/ai-office:/app/data
    env_file:
      - /data/ai-office/.env
```

```bash
docker compose up -d
docker compose logs -f
docker compose down
```

---

## 六、常见问题

| 现象 | 原因与处理 |
| --- | --- |
| 浏览器 `127.0.0.1:8000` 拒绝连接 | `docker ps` 的 Ports 只有 `8000/tcp`，说明启动时漏了 `-p 8000:8000`，删容器重建 |
| 本机 `/health` 正常，公网访问不了 | 云安全组未放行端口，或服务器 ufw/防火墙未开 |
| 页面能开但接口 404 | 确认镜像内存在 `/app/frontend/dist`，且 `FRONTEND_DIST` 未被覆盖 |
| pip 安装长时间停在 `Collecting` | 依赖未锁版本会导致回溯求解；当前 requirements 已锁版本，若改动依赖请保持版本约束一致 |
| `ResolutionImpossible`，提示 pydantic 版本冲突 | `google-genai` 要求 `pydantic>=2.12.5`，requirements 已放宽，不要改回 `2.10.x` |
| `apt-get update` 失败 | Dockerfile 已移除 apt 依赖，健康检查使用镜像自带 Python，无需外网 Debian 源 |
| ngrok 一直 `failed to dial` | 到 ngrok 海外接入点的 TLS 握手被线路阻断，且免费版禁止代理；改用 Cloudflare Tunnel 或直接云服务器部署 |
| 文件上传 413 | 容器内 `MAX_UPLOAD_MB` 与反向代理 `client_max_body_size` 需同时满足 |
| 实时进度不刷新 | 反向代理需关闭 `proxy_buffering`，并保证 `proxy_read_timeout` 足够长 |

---

## 七、安全建议

- 应用本身无登录鉴权，公网暴露前建议加一层访问控制（反向代理 Basic Auth、安全组限制来源 IP、或接入统一登录）；
- 模型 Key 只放在服务器 `.env`（`chmod 600`），不要写入镜像或提交到仓库；
- 定期备份 `/app/data`（数据库 + 上传文件 + 成果文件）；
- 长期运行建议配置日志轮转与磁盘监控，`/app/data/logs` 会持续增长。
