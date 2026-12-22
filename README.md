# Sluice

> 水闸——按策略控制流量、按 Key 分流的多上游模型池网关。

一个轻量级的 AI API 网关，支持多上游平台、模型池路由、客户端 Key 管理，同时兼容 OpenAI 和 Anthropic 两种 API 格式。前端 Vue 3 + Naive UI，后端 FastAPI + SQLite，单容器部署。

## 功能特性

- **多上游平台管理**：配置多个 OpenAI 兼容上游平台（Platform），每个平台可挂多个 API Key（PlatformKey），按 Key 独立做健康跟踪与故障切换
- **模型池路由**：4 种策略
  - `priority` — 按优先级顺序，主路挂掉自动切备
  - `round_robin` — 轮询
  - `weighted` — 加权随机
  - `random` — 纯随机
- **健康感知与回退**：每个 Key 独立统计 429 冷却（3s → 10s → 30s → 60s）、惩罚分与滑动窗口限速；`429 / 401 / 403 / 404 / 408 / 409 / 425 / 5xx / 超时` 自动回退下一个候选 Key，`400 / 413 / 422` 等参数类错误直接返回给客户端；30 分钟粘性会话
- **客户端 Key 管理**：为每个客户端签发独立 Key，绑定到指定模型池，可限定允许的模型列表
- **双 API 格式兼容**：
  - `POST /v1/chat/completions` — OpenAI 格式（流式/非流式）
  - `POST /v1/messages` — Anthropic 格式（自动转换为 OpenAI 调用上游，再转回 Anthropic 响应，支持 `system`、工具调用 `tool_use / tool_result`、图片、采样参数、完整的 Anthropic SSE 事件序列）
  - `GET /v1/models` — 需要客户端 Key 鉴权
- **请求日志与统计**：每次请求记录模型、状态、token、延迟、TTFT；Dashboard 实时展示总览
- **管理后台**：登录 / Dashboard / Platforms / Pools / Keys / Logs / Stats / Health / Rates，单密码登录

## 技术栈

| 层 | 技术 |
|---|---|
| 前端 | Vue 3 + Vite + TypeScript + Pinia + Vue Router + Naive UI + Tailwind CSS + ECharts |
| 后端 | FastAPI + SQLAlchemy 2.0 (async) + Pydantic v2 + httpx |
| 数据库 | SQLite + WAL 模式 |
| 部署 | Docker 多阶段构建 + Docker Compose（单容器，前端在镜像内构建，静态文件由 FastAPI 挂载） |

## 目录结构

```
sluice/
├── Dockerfile                  # 多阶段构建：Node 构建前端 → Python 运行后端
├── docker-compose.yml          # 生产部署编排
├── backend/
│   ├── requirements.txt
│   ├── requirements-dev.txt    # 测试依赖（pytest / pytest-asyncio）
│   ├── pytest.ini
│   ├── tests/                  # 单元测试
│   └── app/
│       ├── main.py             # FastAPI 入口 + SPA 静态挂载
│       ├── config.py           # 环境变量配置
│       ├── database.py         # 异步 session
│       ├── middleware.py       # X-Admin-Key 鉴权
│       ├── schemas.py          # Pydantic 模型
│       ├── models/             # SQLAlchemy 表定义
│       ├── routers/
│       │   ├── auth.py         # 登录（带失败限速）
│       │   ├── platforms.py    # 平台 + 平台 Key 管理（自动同步同名模型池）
│       │   ├── providers.py    # 旧版 Provider 管理（兼容保留）
│       │   ├── pools.py        # 模型池管理
│       │   ├── keys.py         # 客户端 Key 管理
│       │   ├── logs.py         # 请求日志
│       │   ├── stats.py        # 统计聚合
│       │   ├── health.py       # 平台 Key 健康状态
│       │   ├── rates.py        # 费率管理
│       │   └── proxy.py        # 代理 (OpenAI + Anthropic)
│       └── services/
│           ├── pool_router.py        # 4 种路由策略
│           ├── provider_health.py    # 限速窗口/冷却/惩罚/粘性会话
│           ├── proxy.py              # 流式/非流式代理核心
│           └── anthropic_compat.py   # Anthropic <-> OpenAI 协议转换
└── frontend/
    ├── package.json
    ├── vite.config.ts
    └── src/
        ├── views/              # 10 个页面
        ├── components/
        ├── layouts/
        └── ...
```

## 数据模型

11 张表：

| 表 | 用途 |
|---|---|
| `platforms` | 上游平台（name、base_url、models、is_paid） |
| `platform_keys` | 平台 API Key（platform_id、label、api_key、enabled） |
| `pools` | 模型池（name、display_name、strategy） |
| `pool_items` | 模型池成员（pool_id、platform_id、model、priority、weight、费率） |
| `client_keys` | 客户端 Key（key、name、pool_id、allowed_models） |
| `request_logs` | 每次请求记录（model、status、tokens、latency、ttft、请求/响应片段） |
| `daily_stats` | 按日聚合的统计快照 |
| `providers` | 旧版上游配置（迁移兼容保留） |
| `rate_limit_events` | 限速事件（按分钟聚合） |
| `provider_cooldowns` | 旧版冷却记录（兼容保留） |
| `platform_key_cooldowns` | 平台 Key 冷却持久化 |

## 快速开始

### 前置要求
- Docker + Docker Compose
- 本地开发前端时才需要 Node.js 22+ 和 pnpm（生产镜像内会自动构建前端）

### 1. 配置（必填）
管理密码**没有默认值**，必须显式设置，否则应用拒绝启动：
```bash
export ADMIN_PASSWORD='换成强密码'
```
或在 `docker-compose.yml` 同目录创建 `.env`：
```
ADMIN_PASSWORD=换成强密码
```

### 2. 启动
```bash
docker compose up -d --build
```

服务启动后：
- 管理后台：http://localhost:8080
- API 文档：http://localhost:8080/docs
- 健康检查：http://localhost:8080/healthz

### 3. 后台配置流程
1. 浏览器打开 http://localhost:8080，输入 Admin Password 登录
2. 在 **Platforms** 页添加上游平台（base_url 形如 `https://api.openai.com/v1`）和平台 Key；平台配置的每个模型会自动对应一个同名的活动模型池
3. 在 **Pools** 页按需调整模型池成员、策略（priority / round_robin / weighted / random）
4. 在 **Keys** 页签发客户端 Key，绑定到模型池
5. 用客户端 Key 调用网关

## 客户端接入示例

### OpenAI 格式
```bash
curl http://localhost:8080/v1/chat/completions \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <client-key>" \
  -d '{
    "model": "auto",
    "messages": [{"role": "user", "content": "hi"}],
    "stream": false
  }'
```

### Anthropic 格式（兼容 Claude 客户端、CC Switch 等）
```bash
curl http://localhost:8080/v1/messages \
  -H "Content-Type: application/json" \
  -H "x-api-key: <client-key>" \
  -H "anthropic-version: 2023-06-01" \
  -d '{
    "model": "auto",
    "system": "You are a helpful assistant.",
    "messages": [{"role": "user", "content": "hi"}],
    "max_tokens": 1024,
    "stream": false
  }'
```
`/v1/messages` 同时支持 `x-api-key` 和 `Authorization: Bearer` 两种鉴权头。

> **说明**：网关不会改写客户端发送的 `model` 字段，直接用它匹配模型池的 `name`。例如客户端发 `"model": "auto"` 就会路由到名为 `auto` 的模型池。

## 本地开发

### 后端
```bash
cd backend
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
ADMIN_PASSWORD=dev-password uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

### 前端（开发模式热更新）
```bash
cd frontend
pnpm install
pnpm dev      # 默认 http://localhost:5173，代理到 8000
```
生产部署不再依赖仓库里的 `frontend/dist`：Dockerfile 会在 `node:22-alpine` 阶段执行 `pnpm install && pnpm build` 后把产物复制进运行镜像。

### 测试
```bash
cd backend
pip install -r requirements-dev.txt
pytest -q
```

## 配置项

通过环境变量或 `backend/.env` 配置（见 `backend/app/config.py`）：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `HOST` | `0.0.0.0` | 监听地址 |
| `PORT` | `8080` | 监听端口 |
| `DATABASE_URL` | `sqlite+aiosqlite:////app/data/ai_gateway.db` | 数据库 |
| `ADMIN_PASSWORD` | 无（必填） | 管理后台登录密码；未设置时应用拒绝启动 |
| `UPSTREAM_TIMEOUT` | `120` | 上游请求超时（秒） |
| `STRICT_POOL_BINDING` | `false` | `true` 时已绑定模型池的客户端 Key 只能调用该池 |
| `LOG_RETENTION_DAYS` | `30` | 日志保留天数 |
| `STATIC_DIR` | `/app/static` | 前端静态文件目录 |

## 安全说明

- `ADMIN_PASSWORD` 没有默认值，`docker compose` 未设置时会直接报错；登录接口对同一 IP 连续 5 次失败后限速 5 分钟
- `/v1/models` 与 `/v1/chat/completions`、`/v1/messages` 都需要有效的客户端 Key
- 客户端 Key、平台 Key、请求/响应日志片段目前以明文存储在 SQLite 中：请限制 `data/` 目录权限，不要把数据库文件提交到仓库；多租户或公网暴露场景建议自行加密存储或使用更成熟的网关（如 LiteLLM Proxy / new-api）
- 网关会记录 `request_body` / `response_body` 片段（各截断 5000 字符）用于排障，介意请缩短 `LOG_RETENTION_DAYS` 或改造 `services/proxy.py` 的 `make_log` 停止落库正文

## License

MIT