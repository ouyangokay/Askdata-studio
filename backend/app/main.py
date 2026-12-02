from __future__ import annotations

from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .api.routes import router
from .api.dashboard_routes import router as dashboard_router
from .config import BASE_DIR
from .demo_data_lifecycle import DemoDataState, runtime_dataset


logger = logging.getLogger(__name__)
DEMO_DATABASE_DIR = BASE_DIR / "data" / "databases" / "askdata_mock"


@asynccontextmanager
async def lifespan(application: FastAPI):
    with runtime_dataset(DEMO_DATABASE_DIR) as info:
        application.state.demo_data_status = info.state.value
        if info.state != DemoDataState.READY:
            logger.warning("demo_data_status=%s: %s", info.state.value, info.message)
        yield


app = FastAPI(
    title="AskData Studio API",
    version="0.2.0",
    description="基于LangGraph、支持Human-in-the-loop的轻量Text-to-SQL服务",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router)
app.include_router(dashboard_router)
