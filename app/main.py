"""FastAPI application factory."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .api import router
from .db import create_all
from .errors import ApiError


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # 生产跑 alembic upgrade head；SAI_AUTO_CREATE=1 让裸检出一条命令可跑。
    # 测试里置 0，避免在仓库目录里长出一个野库文件。
    if os.getenv("SAI_AUTO_CREATE", "1") == "1":
        create_all()
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="会员空间平台 · 拜访录音告知同意闸门", version="1.0.0",
                  lifespan=lifespan)
    app.include_router(router)

    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.body())

    @app.get("/healthz")
    def healthz() -> dict:
        from .models import Base

        return {"status": "ok", "tables": len(Base.metadata.tables),
                "service": "sai-recording-consent"}

    return app


app = create_app()
