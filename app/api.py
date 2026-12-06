"""只读统计 API：stats / calls / export.csv。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

from . import db

router = APIRouter(prefix="/api", tags=["api"])


def _db_path(request: Request) -> str:
    return request.app.state.settings.db_path


@router.get("/stats")
async def get_stats(
    request: Request,
    days: Annotated[int, Query(ge=1, le=365)] = 7,
) -> dict:
    return db.collect_stats(_db_path(request), days)


@router.get("/calls")
async def list_calls(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    project: Annotated[str | None, Query()] = None,
) -> list[dict]:
    return db.query_calls(_db_path(request), limit=limit, offset=offset, project=project)


@router.get("/calls/{call_id}")
async def get_call(call_id: int, request: Request) -> dict:
    record = db.get_call(_db_path(request), call_id)
    if record is None:
        raise HTTPException(status_code=404, detail="call not found")
    return record


@router.get("/export.csv")
async def export_csv(request: Request) -> Response:
    content = db.export_csv(_db_path(request))
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="llm-lens-calls.csv"'},
    )
