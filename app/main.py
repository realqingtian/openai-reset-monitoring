"""FastAPI 入口：应用装配 + 面板页面。所有 /api/* 路由在 app/api/ 按域拆分。

响应包体与异常处理约定不变：/api/* 统一 {code, data, message} 包体，
异常经 errors.register_exception_handlers 统一转换；/healthz 例外，
docker healthcheck 依赖原样 {"ok": true}。
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from app.api import api_router
from app.core import config as config_mod
from app.core import errors as errors_mod
from app.db import database
from app.services import matcher, poller, rescan, subscriptions

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
# RSSHub 鉴权通过 query 参数传递，httpx 的 INFO 请求日志会泄露参数，保留错误日志即可。
logging.getLogger("httpx").setLevel(logging.WARNING)
ROOT = Path(__file__).resolve().parent.parent
# 前端独立工程（frontend/）的构建产物：面板是 React 单页应用，部署前需先构建
# （cd frontend && bun install && bun run build）；Docker 镜像在构建阶段自动完成
DIST_DIR = ROOT / "frontend" / "dist"
DIST_INDEX = DIST_DIR / "index.html"

# 配置在导入期加载一次：docs 开关要赶在 FastAPI 实例化前生效，lifespan 复用同一份
CFG = config_mod.load_config()
if CFG.demo:
    # 演示模式强制使用独立库：演示数据绝不写入生产库 data/monitor.db
    # （引擎惰性创建，此处改路径对启动后的首次连接生效）
    database.DB_PATH = database.ROOT / "data" / "demo.db"


@asynccontextmanager
async def lifespan(application: FastAPI):
    await database.init_db(CFG)
    application.state.cfg = CFG
    application.state.rules = matcher.compile_rules(CFG.matcher.rules)
    # 默认禁用自动重定向以防 SSRF / 凭证透传；确需跟随的源（如 RSSHub）按请求显式开启
    application.state.client = httpx.AsyncClient(follow_redirects=False)
    application.state.poll_lock = asyncio.Lock()
    # 启动回扫先于轮询创建任务：经 poll_lock 串行，用当前规则补齐历史命中后再开轮
    rescan_task = asyncio.create_task(rescan.rescan_once(application))
    task = asyncio.create_task(poller.poll_loop(application))
    visitor_task = asyncio.create_task(subscriptions.delivery_loop(CFG))
    try:
        yield
    finally:
        for t in (rescan_task, task, visitor_task):
            t.cancel()
        try:
            results = await asyncio.gather(rescan_task, task, visitor_task, return_exceptions=True)
            for res in results:
                if isinstance(res, BaseException) and not isinstance(res, asyncio.CancelledError):
                    raise res
        finally:
            try:
                await application.state.client.aclose()
            finally:
                await database.get_engine().dispose()


# API 自动文档仅在开发/调试环境（MONITOR_ENV=debug）开放；生产环境不注册这些路由
_DOCS_URL: Optional[str] = "/docs" if CFG.docs_enabled else None
_REDOC_URL: Optional[str] = "/redoc" if CFG.docs_enabled else None
_OPENAPI_URL: Optional[str] = "/openapi.json" if CFG.docs_enabled else None

app = FastAPI(
    title="OpenAI Reset Monitoring",
    lifespan=lifespan,
    docs_url=_DOCS_URL,
    redoc_url=_REDOC_URL,
    openapi_url=_OPENAPI_URL,
)
# 前端构建产物的静态资产（favicon / JS / CSS 均带指纹）；api_router 已先注册，不受通配挂载影响
if (DIST_DIR / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=DIST_DIR / "assets"), name="assets")
errors_mod.register_exception_handlers(app)
app.include_router(api_router)


@app.get("/", response_class=HTMLResponse)
async def index():
    # no-cache：页面更新后浏览器刷新即可拿到最新版，避免旧缓存误导。
    # 未构建前端时给出明确指引（HTTP 503），而不是静默空白页。
    if DIST_INDEX.exists():
        return HTMLResponse(DIST_INDEX.read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})
    hint = "面板前端尚未构建：请先执行 cd frontend && bun install && bun run build，然后重启服务。"
    return HTMLResponse(
        f"<meta charset='utf-8'><body style=\"font-family:sans-serif;padding:40px\"><h2>503 面板未就绪</h2><p>{hint}</p></body>",
        status_code=503,
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/service-worker.js")
async def service_worker():
    sw_path = DIST_DIR / "service-worker.js"
    if not sw_path.is_file():
        return PlainTextResponse("service-worker.js not found", status_code=404, headers={"Cache-Control": "no-cache"})
    return FileResponse(
        sw_path,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"},
    )


if __name__ == "__main__":
    uvicorn.run("app.main:app", host=CFG.service.host, port=int(CFG.service.port), log_level="info")
