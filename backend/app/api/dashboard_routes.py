from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query

from .routes import require_admin
from ..dashboard_models import DashboardOptions, DashboardOverview, DashboardRegionDetail, MonthValue
from ..querying.dashboard_repository import DashboardDataError
from ..services.dashboard_service import DashboardMonthError, DashboardRegionError, DashboardService


router = APIRouter(
    prefix="/api/dashboard", tags=["经营看板"], dependencies=[Depends(require_admin)],
    responses={401: {"description": "请先登录"}, 403: {"description": "仅管理员可访问"}, 503: {"description": "经营数据不可用"}},
)
dashboard_service = DashboardService()
MonthQuery = Annotated[MonthValue, Query(description="统计月份，格式 YYYY-MM")]


def _invoke(operation: Callable[..., dict], *args: Any) -> dict:
    try:
        return operation(*args)
    except DashboardDataError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except DashboardMonthError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except DashboardRegionError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.get("/options", response_model=DashboardOptions, summary="获取看板月份与数据状态")
def options() -> dict:
    return _invoke(dashboard_service.options)


@router.get("/overview", response_model=DashboardOverview, summary="获取经营概览", responses={400: {"description": "月份不在支持范围内"}})
def overview(month: MonthQuery) -> dict:
    return _invoke(dashboard_service.overview, month)


@router.get("/regions/{region}", response_model=DashboardRegionDetail, summary="获取地区回款详情", responses={400: {"description": "月份不在支持范围内"}, 404: {"description": "地区不存在"}})
def region_detail(region: str, month: MonthQuery) -> dict:
    return _invoke(dashboard_service.region, region, month)
