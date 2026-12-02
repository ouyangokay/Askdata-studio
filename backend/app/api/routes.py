from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Header, HTTPException

from ..errors import ClarificationExpiredError, PipelineStageError
from ..models import (
    ClarificationRequest,
    ConfirmationDecision,
    AnalysisRetryRequest,
    LoginRequest,
    QueryRequest,
    QueryResult,
    SaveFieldMemoryRequest,
    SaveMemoryRequest,
    SchemaTable,
    WorkspaceConfig,
)
from ..security import AuthService, AuthUser
from ..services.analysis_confirmations import ConfirmationConflict
from ..services.askdata_service import AskDataService, AnalysisContextInvalid, AnalysisDataUnavailable


router = APIRouter(prefix="/api")
service = AskDataService()
auth_service = AuthService()


def require_user(
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> AuthUser:
    user = auth_service.authenticate(authorization)
    if not user:
        raise HTTPException(status_code=401, detail="请先登录")
    return user


def require_admin(user: AuthUser = Depends(require_user)) -> AuthUser:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="仅管理员可以执行该操作")
    return user


@router.get("/health")
def health() -> dict:
    return {"status": "ok", **service.status()}


@router.post("/auth/login")
def login(payload: LoginRequest, authorization: str | None = Header(default=None, alias="Authorization")) -> dict:
    result = auth_service.login(payload.username, payload.password)
    if not result:
        raise HTTPException(status_code=401, detail="账号或密码错误")
    token, user = result
    previous=auth_service.authenticate(authorization)
    if previous and previous.user_id!=user.user_id:
        service.analysis_confirmations.invalidate_user(previous.user_id)
    return {"access_token": token, "token_type": "bearer", "user": user.public()}


@router.get("/auth/me")
def me(user: AuthUser = Depends(require_user)) -> dict[str, str]:
    return user.public()


@router.post("/auth/logout")
def logout(
    authorization: str | None = Header(default=None, alias="Authorization"),
    user: AuthUser = Depends(require_user),
) -> dict[str, bool]:
    service.analysis_confirmations.invalidate_user(user.user_id)
    auth_service.logout(authorization)
    return {"logged_out": True}


@router.get("/schema", response_model=list[SchemaTable])
def schema(
    user: AuthUser = Depends(require_user),
) -> list[dict]:
    return service.visible_schema(user.user_id)


@router.get("/schema/search")
def search_schema(
    q: str,
    threshold: float | None = None,
    user: AuthUser = Depends(require_user),
) -> dict:
    if not q.strip():
        raise HTTPException(status_code=400, detail="检索问题不能为空")
    if threshold is not None and not 0 <= threshold <= 1:
        raise HTTPException(status_code=400, detail="阈值必须在0到1之间")
    try:
        return service.search_schema(q.strip(), threshold, user.user_id)
    except PipelineStageError as error:
        raise HTTPException(
            status_code=502,
            detail=f"{error.stage}失败：{error.message}",
        ) from error


@router.post("/schema/index/rebuild")
def rebuild_schema_index(_: AuthUser = Depends(require_admin)) -> dict:
    try:
        return service.rebuild_schema_index()
    except PipelineStageError as error:
        raise HTTPException(
            status_code=502,
            detail=f"{error.stage}失败：{error.message}",
        ) from error


@router.get("/config")
def config(_: AuthUser = Depends(require_user)) -> dict:
    return service.status()


@router.get("/mcp/tools")
def mcp_tools(
    user: AuthUser = Depends(require_user),
) -> list[dict]:
    """查看模型可用的MCP工具及其输入输出Schema。"""
    return service.list_mcp_tools(user.user_id)


@router.get("/skills")
def skills(_: AuthUser = Depends(require_user)) -> list[dict]:
    """查看当前启用的应用级Skill。"""
    return service.list_skills()


@router.get("/conversations")
def conversations(user: AuthUser = Depends(require_user)) -> list[dict]:
    return service.context.archive.conversation_summaries(user.user_id)


@router.get("/conversations/{session_id}")
def conversation(session_id: str, user: AuthUser = Depends(require_user)) -> dict:
    item = service.context.archive.conversation_detail(user.user_id, session_id)
    if item is None:
        raise HTTPException(status_code=404, detail="对话不存在")
    scoped_id = f"{user.user_id}:{session_id}"
    pending = service.context.latest_pending(scoped_id)
    for turn in item["turns"]:
        result = turn["result"]
        if result.get("status") == "waiting_clarification":
            resumable = bool(pending and pending["result"].task_id == result.get("task_id"))
            if resumable and result.get("confirmation"):
                try:
                    confirmation = service.analysis_confirmations.read(pending["confirmation_context"], pending["result"].analysis_plan)
                    resumable = confirmation.status == "waiting_confirmation"
                except (ConfirmationConflict, PermissionError, KeyError):
                    resumable = False
            turn["clarification_resumable"] = resumable
    return item


@router.put("/conversations/{session_id}/workspace")
def save_conversation_workspace(
    session_id: str,
    payload: WorkspaceConfig,
    user: AuthUser = Depends(require_user),
) -> dict[str, bool]:
    try:
        if payload.analysis_context:
            service.validate_analysis_context(payload.analysis_context.model_dump(mode="json"), user.user_id)
        saved = service.save_conversation_workspace(
            user.user_id, session_id, payload.model_dump(mode="json", exclude_none=True)
        )
    except AnalysisDataUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except AnalysisContextInvalid as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except sqlite3.Error as error:
        raise HTTPException(status_code=503, detail="工作区保存失败，请稍后重试") from error
    if not saved:
        raise HTTPException(status_code=404, detail="对话不存在")
    return {"saved": True}


@router.delete("/conversations/{session_id}")
def delete_conversation(session_id: str, user: AuthUser = Depends(require_user)) -> dict[str, bool]:
    try:
        deleted = service.delete_conversation(user.user_id, session_id)
    except sqlite3.Error as error:
        raise HTTPException(status_code=503, detail="对话删除失败，请稍后重试") from error
    if not deleted:
        raise HTTPException(status_code=404, detail="对话不存在")
    return {"deleted": True}


@router.post("/query", response_model=QueryResult)
def query(
    payload: QueryRequest,
    user: AuthUser = Depends(require_user),
) -> QueryResult:
    workspace = payload.workspace.model_dump(mode="json", exclude_none=True) if payload.workspace else None
    try:
        return service.submit(payload.query, payload.session_id, workspace, user.user_id)
    except AnalysisDataUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except AnalysisContextInvalid as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except sqlite3.Error as error:
        raise HTTPException(status_code=503, detail="会话归档保存失败，请稍后重试") from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


@router.post("/tasks/{task_id}/clarify", response_model=QueryResult)
def clarify(
    task_id: str,
    payload: ClarificationRequest,
    user: AuthUser = Depends(require_user),
) -> QueryResult:
    try:
        return service.clarify(task_id, payload.option_id, user_id=user.user_id)
    except ClarificationExpiredError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except sqlite3.Error as error:
        raise HTTPException(status_code=503, detail="会话归档保存失败，请稍后重试") from error
    except KeyError as error:
        raise HTTPException(status_code=404, detail="查询任务不存在") from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail="无效的澄清选项") from error
    except AnalysisDataUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except AnalysisContextInvalid as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error


@router.get("/tasks/{task_id}", response_model=QueryResult)
def task(
    task_id: str,
    user: AuthUser = Depends(require_user),
) -> QueryResult:
    try:
        return service.get_task(task_id, user.user_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="查询任务不存在") from error
    except AnalysisDataUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except AnalysisContextInvalid as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error


def _analysis_confirmation(task_id, user, decision=None):
    try:
        return service.analysis_confirmation(task_id,user.user_id,decision)
    except KeyError as error:
        raise HTTPException(status_code=404,detail="查询任务不存在") from error
    except PermissionError as error:
        raise HTTPException(status_code=403,detail=str(error)) from error
    except ConfirmationConflict as error:
        raise HTTPException(status_code=409,detail=str(error)) from error
    except AnalysisDataUnavailable as error:
        raise HTTPException(status_code=503,detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422,detail=str(error)) from error


@router.get("/tasks/{task_id}/analysis-confirmation", response_model=QueryResult)
def read_analysis_confirmation(task_id: str, user: AuthUser = Depends(require_user)):
    return _analysis_confirmation(task_id,user)


@router.post("/tasks/{task_id}/analysis-confirmation", response_model=QueryResult)
def decide_analysis_confirmation(task_id: str, payload: ConfirmationDecision, user: AuthUser = Depends(require_user)):
    return _analysis_confirmation(task_id,user,payload)


@router.post("/tasks/{task_id}/analysis-items/{item_id}/retry", response_model=QueryResult)
def retry_analysis_item(task_id: str, item_id: str, payload: AnalysisRetryRequest, user: AuthUser = Depends(require_user)):
    try:
        return service.retry_analysis_item(task_id,item_id,user.user_id,payload.plan_version,payload.result_version)
    except KeyError as error:
        raise HTTPException(status_code=404,detail="查询任务或项目不存在") from error
    except PermissionError as error:
        raise HTTPException(status_code=403,detail=str(error)) from error
    except ConfirmationConflict as error:
        raise HTTPException(status_code=409,detail=str(error)) from error
    except AnalysisDataUnavailable as error:
        raise HTTPException(status_code=503,detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422,detail=str(error)) from error


@router.post("/memories")
def save_memory(
    payload: SaveMemoryRequest,
    user: AuthUser = Depends(require_user),
) -> dict[str, bool]:
    try:
        service.save_memory(payload.task_id, user.user_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail="没有可保存的查询结果") from error
    except AnalysisDataUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except AnalysisContextInvalid as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    return {"saved": True}


@router.get("/memories")
def memories(user: AuthUser = Depends(require_user)) -> list[dict]:
    return service.list_memories(user.user_id)


@router.post("/memories/fields")
def save_field_memory(
    payload: SaveFieldMemoryRequest,
    user: AuthUser = Depends(require_user),
) -> dict[str, bool]:
    try:
        service.save_field_memory(
            payload.table_id,
            payload.name,
            payload.label,
            payload.field_type,
            user.user_id,
        )
    except AnalysisDataUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except AnalysisContextInvalid as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except PermissionError as error:
        raise HTTPException(status_code=403, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return {"saved": True}


@router.delete("/memories/{memory_id}")
def delete_memory(
    memory_id: str,
    user: AuthUser = Depends(require_user),
) -> dict[str, bool]:
    service.delete_memory(memory_id, user.user_id)
    return {"deleted": True}
