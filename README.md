# llm-lens

零侵入的本地 LLM 调用观测代理。把 OpenAI SDK 的 `base_url` 指向它，就能在本地记录每次调用的 **token、成本、延迟、TTFT、错误**，数据只落在本机 SQLite。

> 一个单文件、无前端框架、无 Redis、无云依赖的可观测小工具。适合个人开发者和中小团队自托管。

## 痛点

- 成本不透明：月底才发现某个功能烧掉了大量 token，但不知道是哪个模型、哪个项目。
- 性能不透明：只看到“有点慢”，不知道 P50/P95，更不知道流式请求的首字延迟（TTFT）。
- 排障困难：上游偶发 429/500，业务日志里只有一句“请求失败”。
- 接入成本高：成熟的 LLM 可观测平台通常要改代码、装 SDK、把 prompt 传到云端，隐私和迁移成本都不低。

`llm-lens` 的做法是：**只改一个 `base_url`，其他什么都不用动**。

## 功能

- 透明转发 `POST /v1/chat/completions`，原样传递请求体、`Authorization` 等请求头。
- 非流式：透传状态码、响应体与关键响应头，解析 `usage` 记录 token 与成本。
- 流式：SSE **边收边发**，不整体缓冲；解析最终 usage chunk，记录首字时间 TTFT；客户端断开也会落一条 `error=client_disconnect` 的记录。
- 上游非 2xx：原样返回状态码和响应体，同时记录错误摘要。
- 异步批量写库：请求只入队，后台任务合并写入；写库失败只记日志，不影响响应。
- 本地 SQLite（WAL），按 `project` / `model` / 时间建索引，支持保留天数清理。
- 内置主流模型价格表；未知模型成本记 0 并标记 `cost_known=false`。
- 默认只记录脱敏后的前 80 字符 preview，不落盘完整 prompt。
- 单页看板（内联 CSS/JS，无 CDN）、统计 API、CSV 导出。
- 自带假上游、演示数据脚本与压测脚本，开箱即可验证。

## 架构

```
┌──────────────┐    POST /v1/chat/completions     ┌──────────────────────────────┐
│ OpenAI SDK   │ ───────────────────────────────► │  llm-lens :8787              │
│ base_url ────┼───────────────────────────────►  │                              │
└──────────────┘ ◄──── JSON / SSE 原样透传 ────── │  ① 转发 headers + body       │
                                                  │  ② 边收边发 SSE              │
                                                  │  ③ 解析 usage / TTFT         │
                                                  │  ④ asyncio.Queue             │
                                                  │        │                     │
                                                  │        ▼                     │
                                                  │  ⑤ 后台批量写 SQLite (WAL)   │
                                                  │  ⑥ /api/* + 单页看板         │
                                                  └──────────────┬───────────────┘
                                                                 │ httpx
                                                                 ▼
                                                  上游 LLM（默认 api.openai.com）
```

## 快速开始

```powershell
git clone <your-repo-url> && cd llm-lens
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
uvicorn app.main:app --port 8787
# 打开 http://127.0.0.1:8787/
```

业务代码只需要改一行：

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8787/v1", api_key="sk-...")
```

调用时可选加 `X-LLM-Project` 头区分项目：

```python
client.chat.completions.create(
    model="gpt-4o-mini",
    messages=[{"role": "user", "content": "hello"}],
    extra_headers={"X-LLM-Project": "my-app"},
)
```

流式请求如果希望拿到 usage，请让上游返回 usage（OpenAI 需要 `stream_options={"include_usage": True}`）。

## Docker

```bash
docker compose up --build
```

默认监听 `0.0.0.0:8787`，数据库挂载到名为 `llm-lens-data` 的卷。上游通过 `LLM_LENS_UPSTREAM` 配置；API key 仍然由客户端 `Authorization` 传入，代理不保存。

## 配置

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `LLM_LENS_UPSTREAM` | `https://api.openai.com` | 上游地址，任意兼容 OpenAI 协议的服务 |
| `LLM_LENS_DB_PATH` | `llm-lens.db` | SQLite 文件路径 |
| `LLM_LENS_HOST` | `127.0.0.1` | 监听地址（Docker 内为 `0.0.0.0`） |
| `LLM_LENS_PORT` | `8787` | 监听端口 |
| `LLM_LENS_RETENTION_DAYS` | `0` | 保留天数，`0` 表示永久保留；启动时清理 |
| `LLM_LENS_PREVIEW_CHARS` | `80` | preview 截断字符数 |
| `LLM_LENS_QUEUE_SIZE` | `10000` | 写库队列上限，满时丢弃并告警 |
| `LLM_LENS_BATCH_SIZE` | `100` | 单批最大写入条数 |
| `LLM_LENS_FLUSH_INTERVAL_MS` | `500` | 批量写入最大等待时间（毫秒） |
| `LLM_LENS_REQUEST_TIMEOUT` | `600` | 上游请求超时（秒） |

复制 `.env.example` 为 `.env` 即可本地覆盖。**不要**在 `.env` 里放真实 API key：key 由客户端透传，代理只用于转发。

## API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/v1/chat/completions` | 透明转发，响应头带 `X-LLM-Lens-Trace-Id` |
| `GET` | `/api/stats?days=7` | 汇总、按模型、按天、延迟分位数 |
| `GET` | `/api/calls?limit=50&offset=0&project=` | 分页调用列表 |
| `GET` | `/api/calls/{id}` | 单条调用详情 |
| `GET` | `/api/export.csv` | 全量 CSV 导出 |
| `GET` | `/healthz` | 健康检查 |
| `GET` | `/` | 单页看板 |

`/api/stats` 返回结构示例：

```json
{
  "days": 7,
  "totals": {"calls": 128, "cost": 0.0123, "tokens": 45678, "error_rate": 0.0156},
  "by_model": [{"model": "gpt-4o-mini", "calls": 80, "tokens": 30000, "cost": 0.003, "avg_latency_ms": 812.4, "errors": 1}],
  "by_day": [{"date": "2026-12-01", "calls": 12, "cost": 0.001, "tokens": 3000}],
  "latency": {"p50": 720.1, "p95": 1800.5, "samples": 128}
}
```

## 指标口径

- **token**：优先取上游响应 `usage`；流式取最后一个包含 usage 的 chunk。也兼容 `input_tokens` / `output_tokens` 字段。
- **成本**：`(prompt_tokens × 输入单价 + completion_tokens × 输出单价) / 1,000,000`，单位美元。价格表在 `app/pricing.py`，按模型名前缀匹配（支持日期后缀和厂商前缀）。未知模型或缺少 usage 时 `cost=0`、`cost_known=false`。
- **延迟 latency_ms**：从代理发出上游请求到响应体结束。非流式为完整响应耗时；流式为流结束或客户端断开的耗时。
- **TTFT**：从请求开始到第一个包含 `content` / `reasoning_content` / `tool_calls` 的 SSE delta 的时间；非流式为 `null`。
- **错误率**：`(status >= 400 OR error IS NOT NULL) / calls`。客户端主动断开会计入 `client_disconnect`。
- **P50/P95**：对窗口内 `latency_ms` 使用最近秩法（nearest-rank）。
- **days=N**：UTC 自然日窗口，包含今天及前 N-1 天。
- **preview**：取首条 user 消息（或多模态文本块），先遮蔽 `sk-` key、邮箱、手机号，再截断到设定字符数。完整 prompt 不落盘。

## 实测

> 环境：Windows 11 / PowerShell 7 / Python 3.13 / 本机回环；非流式请求，直连与经代理使用同一组客户端连接池。

**单并发（贴近个人本地使用）**

| 路径 | P50 | P95 |
| --- | ---: | ---: |
| 直连假上游（0 ms 延迟） | 1.71 ms | 2.01 ms |
| 经 llm-lens 代理 | 3.78 ms | 4.24 ms |
| **代理额外开销** | **+2.07 ms** | **+2.23 ms** |

**并发 10（各 200 次，假上游固定延迟 3 ms）**

| 路径 | P50 | P95 |
| --- | ---: | ---: |
| 直连假上游 | 16.49 ms | 32.09 ms |
| 经 llm-lens 代理 | 27.00 ms | 68.43 ms |
| **代理额外开销** | **+10.51 ms** | **+36.34 ms** |

单并发下代理只多约 2 ms；高并发时 Windows 回环上多一次 ASGI + HTTP 转发会被放大，P95 抖动明显。相对真实 LLM 调用常见的数百毫秒到数秒延迟，这个量级可以忽略；流式路径边收边发，不会等待完整响应。

## 开发与验证

```bash
pip install -e ".[dev]"
ruff check .
pytest -q
```

### 假上游

```bash
python scripts/fake_upstream.py --port 8899 --delay-ms 20
```

### 演示数据（约 500 条）

```bash
python scripts/seed_demo.py --db-path demo.db --count 500
# 用 demo.db 启动看板查看效果
```

### 压测

```bash
python scripts/bench_proxy.py --count 200 --concurrency 10 --delay-ms 5
```

脚本会自动拉起假上游与代理（使用临时数据库），分别压直连与经代理，并输出 JSON；已有服务时加 `--no-spawn`。

## 项目结构

```
llm-lens/
├── app/
│   ├── main.py          # FastAPI 入口与生命周期
│   ├── config.py        # pydantic-settings 配置
│   ├── proxy.py         # 透明转发、SSE 解析、TTFT
│   ├── writer.py        # asyncio.Queue 批量写库
│   ├── db.py            # SQLite schema、查询、CSV
│   ├── pricing.py       # 内置模型价格表
│   ├── privacy.py       # 脱敏与 preview
│   ├── api.py           # 只读统计 API
│   └── dashboard.py     # 自包含单页看板
├── scripts/
│   ├── fake_upstream.py
│   ├── seed_demo.py
│   └── bench_proxy.py
├── tests/
├── pyproject.toml
├── Dockerfile
├── docker-compose.yml
└── .github/workflows/ci.yml
```

## 局限

- 目前只代理 `/v1/chat/completions`；`/v1/responses`、embeddings、原生 Anthropic 协议尚未覆盖。
- 单文件 SQLite 适合单机、单实例；多实例部署需要把数据库换成共享存储或做聚合。
- usage 依赖上游返回，缺失时 token/成本为空或 0。
- 价格表是静态的，供应商调价后需要手动更新 `app/pricing.py`。
- 请求体会完整读入内存后再转发，超大请求（几十 MB）不在优化范围内。
- 代理会解码上游压缩响应后转发，因此不保留 `content-encoding`（避免客户端二次解码）。
- 默认只监听 `127.0.0.1`，且没有内置鉴权；不要直接暴露到公网。
- 客户端断开的记录状态码仍是上游状态码，需要结合 `error=client_disconnect` 判断。

## Roadmap

- [ ] 支持 `/v1/responses`、embeddings 与 Anthropic 原生协议
- [ ] 预算 / 阈值告警（按天、按项目）
- [ ] 看板按项目筛选与时间范围切换
- [ ] 调用详情页展示请求/响应脱敏摘要
- [ ] OpenTelemetry / OTLP 导出
- [ ] 多实例聚合方案（可选 Postgres 后端）

## License

MIT © 2026 ChunQiuHS
