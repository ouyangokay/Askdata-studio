# AskData Studio

AskData Studio 是一个本地运行的自然语言问数示例。前端使用 Vue 3，后端使用 FastAPI、LangGraph 和 DuckDB，可检索字段 Schema、生成并执行 SQL，再以表格和文字返回结果。

## 环境要求

- Windows、macOS 或 Linux
- Python 3.11
- Node.js 20.19 或更高版本（仅运行前端）
- 调用问数功能需要兼容 OpenAI API 的 LLM、Embedding 和 Rerank 服务及相应 API Key

以下命令均从仓库根目录执行。首次启动前端需在 `frontend` 目录安装 npm 依赖。

## 配置并启动后端

Windows PowerShell：

```powershell
cd backend
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
# 编辑 .env，填写 LLM_API_KEY
.\.venv\Scripts\python.exe run.py
```

##清空代理配置
$env:HTTP_PROXY = ''
$env:HTTPS_PROXY = ''
$env:ALL_PROXY = ''
.\.venv\Scripts\python.exe run.py

macOS / Linux：

```bash
cd backend
python3.11 -m venv .venv
./.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
# 编辑 .env，填写 LLM_API_KEY
./.venv/bin/python run.py
```

`.env.example` 已给出 DashScope 兼容接口和模型默认值；使用其他服务时请相应修改 `LLM_BASE_URL`、`LLM_MODEL`、`EMBEDDING_MODEL`、`RERANK_MODEL` 及可选的 Embedding/Rerank 地址。仅浏览前端或使用不触发模型调用的功能时，可以暂不配置 Key；问数流程需要有效凭据。

后端启动后监听 `http://127.0.0.1:8000`。演示 CSV 数据位于 `backend/data/databases/askdata_mock`，缺少时服务会自动生成。

## 启动前端

在另一个终端，从仓库根目录执行：

```powershell
cd frontend
npm install
npm run dev
```

macOS / Linux 同样使用以上命令。Windows 仓库提供本地 Node 包装器时，也可以在 `frontend` 执行 `..\.node\npm.cmd run dev`，无需依赖全局 npm shim。

打开 `http://127.0.0.1:5173`。Vite 会将 `/api` 请求代理到本地后端。API 文档在 `http://127.0.0.1:8000/docs`，健康检查在 `http://127.0.0.1:8000/api/health`。

## 历史对话归档与部署

会话归档默认启用，`SESSION_ARCHIVE_ENABLED=true` 控制开关。`SESSION_ARCHIVE_PATH` 默认是 `data/session_archive.db`，相对路径以 `backend` 为基准；也可设置绝对路径。部署时应把数据库文件放在可写、重启后保留的持久化目录，并备份该文件。环境变量优先于 `backend/.env`；已有 `.env` 若设置为 `false`，需改为 `true` 并重启后端。启用前仅保存在页面内存中的历史无法恢复。

目前仅支持单个后端进程操作该归档；不要用多个 worker 或多个实例共享同一 SQLite 文件。不同设备需访问同一个后端和归档，同账号重新登录后可读取历史；不会实时同步已打开的页面。默认服务只监听 `127.0.0.1`，且 CORS 仅允许本地前端；实际跨设备使用还需部署可访问的服务地址、配置代理和允许的前端来源，并替换演示认证。当前演示认证令牌保存在后端进程内，重启后需要重新登录。服务重启前尚未完成的澄清无法继续，请重新提交原问题；不可用的历史结果引用会在页面中提示。

## 运行测试

后端完整测试使用独立的临时归档，避免修改真实历史。Windows PowerShell 示例：

```powershell
cd backend
$env:SESSION_ARCHIVE_ENABLED = 'true'
$env:SESSION_ARCHIVE_PATH = Join-Path $env:TEMP 'askdata-test-archive.db'
$env:LLM_API_KEY = ''
.\.venv\Scripts\python.exe -m unittest discover -s tests -p 'test_*.py'
```

测试后可删除专用测试归档；不要使用正在运行的服务的归档路径。前端在 `frontend` 目录执行 `npm run build`，Windows 也可在仓库根目录执行 `.\.node\node.exe --test frontend/tests/*.test.mjs` 运行前端自动化测试。

## 演示账号与示例问题

- 管理员：`admin` / `admin123`
- 销售用户：`sales` / `sales123`

登录后可以试问“查询本月各地区销售额”、“按客户等级统计本月销售额”或“对比本月各地区销售额和销售目标”。结果支持查看 SQL、翻页、导出 Excel，以及保存字段或结果供后续分析。

## 常见问题

- **端口已占用：** 后端默认使用 8000，前端使用 5173；请释放对应端口后重试。前端启用了 `strictPort`，不会自动换端口。
- **模型请求失败：** 检查 `backend/.env` 中的 Key、服务地址和模型名称，并确认服务商账户开通了对应模型。
- **npm 找不到 Node：** 安装并激活符合要求的 Node.js 版本。Windows 可尝试仓库自带的 `frontend/npm-local.cmd` 包装器或 `..\.node\npm.cmd`。
