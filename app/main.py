"""FastAPI application: entry intake, manuscript intake/withdrawal, packages."""
from __future__ import annotations

from typing import List

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

from . import services
from .database import init_db
from .schemas import (
    DownloadResult,
    EntryBatchIn,
    EntryOut,
    ManuscriptIn,
    ManuscriptOut,
    PackageDetail,
    PackageSummary,
    WithdrawResult,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="维修手册译审稿交接服务",
    description="接收新版手册条目与可按稿号撤回的旧审稿，生成内容固定的 JSON 交接包，"
                "下载前用现行有效审稿复核全部预填项。",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


# ---------------------------------------------------------------- entries

@app.post("/entries", response_model=List[EntryOut], status_code=201,
          tags=["新版条目"])
def upsert_entries(batch: EntryBatchIn) -> List[EntryOut]:
    if not batch.entries:
        raise HTTPException(422, "entries 不能为空")
    services.upsert_entries([e.model_dump() for e in batch.entries])
    return [EntryOut(**dict(r)) for r in services.list_entries()]


@app.get("/entries", response_model=List[EntryOut], tags=["新版条目"])
def get_entries() -> List[EntryOut]:
    return [EntryOut(**dict(r)) for r in services.list_entries()]


# ------------------------------------------------------------ manuscripts

@app.post("/manuscripts", status_code=201, tags=["旧审稿"])
def ingest_manuscript(payload: ManuscriptIn) -> dict:
    try:
        return services.ingest_manuscript(payload.model_dump())
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/manuscripts", response_model=List[ManuscriptOut], tags=["旧审稿"])
def get_manuscripts() -> List[ManuscriptOut]:
    return [ManuscriptOut(**dict(r)) for r in services.list_manuscripts()]


@app.post("/manuscripts/{manuscript_no}/withdraw",
          response_model=WithdrawResult, tags=["旧审稿"])
def withdraw_manuscript(manuscript_no: str) -> WithdrawResult:
    try:
        return WithdrawResult(**services.withdraw_manuscript(manuscript_no))
    except KeyError:
        raise HTTPException(404, f"稿号不存在: {manuscript_no}")


@app.post("/manuscripts/{manuscript_no}/reinstate",
          response_model=ManuscriptOut, tags=["旧审稿"])
def reinstate_manuscript(manuscript_no: str) -> ManuscriptOut:
    try:
        services.reinstate_manuscript(manuscript_no)
    except KeyError:
        raise HTTPException(404, f"稿号不存在: {manuscript_no}")
    rows = [r for r in services.list_manuscripts() if r["manuscript_no"] == manuscript_no]
    return ManuscriptOut(**dict(rows[0]))


# -------------------------------------------------------------- packages

@app.post("/packages", status_code=201, response_model=PackageSummary,
          tags=["交接包"])
def generate_package() -> PackageSummary:
    result = services.generate_package()
    rows = [r for r in services.list_packages() if r["package_no"] == result["package_no"]]
    return PackageSummary(**dict(rows[0]))


@app.get("/packages", response_model=List[PackageSummary], tags=["交接包"])
def list_packages() -> List[PackageSummary]:
    return [PackageSummary(**dict(r)) for r in services.list_packages()]


@app.get("/packages/{package_no}", response_model=PackageDetail, tags=["交接包"])
def get_package(package_no: str) -> PackageDetail:
    detail = services.get_package_detail(package_no)
    if detail is None:
        raise HTTPException(404, f"交接包不存在: {package_no}")
    return PackageDetail(**detail)


@app.get("/packages/{package_no}/download", tags=["交接包"])
def download_package(package_no: str) -> JSONResponse:
    """下载前复核：任一预填项无法唯一确定或与包内不符 -> 整包停发 (409)。"""
    try:
        result = services.verify_for_download(package_no)
    except KeyError:
        raise HTTPException(404, f"交接包不存在: {package_no}")
    if not result["downloadable"]:
        return JSONResponse(status_code=409, content=result)
    return JSONResponse(
        status_code=200,
        content=result["package"],
        headers={"Content-Disposition": f'attachment; filename="{package_no}.json"'},
    )


@app.get("/packages/{package_no}/verify", response_model=DownloadResult,
         tags=["交接包"])
def verify_package(package_no: str) -> DownloadResult:
    try:
        return DownloadResult(**services.verify_for_download(package_no))
    except KeyError:
        raise HTTPException(404, f"交接包不存在: {package_no}")
