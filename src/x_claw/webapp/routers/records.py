"""Routes that read or update persisted sessions, runs and memories."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from ...observability import audit_logger
from ...storage import ApprovalNotPending
from ..schemas import InboxMessageRequest, SessionForkRequest, SessionUpdateRequest
from ..utils.trace import visible_trace


def build_records_router() -> APIRouter:
    from ...dependencies import (
        agent_task_store,
        approval_service,
        memory_store,
        request_task_service,
        run_service,
        session_service,
        agent_inbox,
    )

    router = APIRouter(prefix="/v1", tags=["records"])

    @router.get("/memories")
    async def list_memories(scope: str | None = None, session_id: str | None = None):
        try:
            memories = memory_store.list(scope=scope, session_id=session_id)
            pending = memory_store.pending(scope=scope, session_id=session_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {
            "memories": memories,
            "pending": pending,
            "search_profile": memory_store.search_profile(),
        }

    @router.get("/memories/search")
    async def search_memories(
        q: str, limit: int = 5, scope: str = "shared", session_id: str | None = None
    ):
        try:
            results = memory_store.search(
                q,
                limit=max(1, min(limit, 50)),
                scope=scope,
                session_id=session_id,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {
            "query": q,
            "scope": scope,
            "session_id": session_id,
            "search_profile": memory_store.search_profile(),
            "results": [
                {
                    "id": item.id,
                    "kind": item.kind,
                    "content": item.content,
                    "importance": item.importance,
                    "score": item.score,
                    "keyword_score": item.keyword_score,
                    "vector_score": item.vector_score,
                    "importance_score": item.importance_score,
                    "recency_score": item.recency_score,
                    "source_session_id": item.source_session_id,
                    "source_run_id": item.source_run_id,
                }
                for item in results
            ],
        }

    @router.post("/memories/candidates/{candidate_id}/approve")
    async def approve_memory(candidate_id: str):
        try:
            memory = memory_store.approve(candidate_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        audit_logger.info(
            "memory.candidate.approved",
            {"candidate_id": candidate_id, "memory_id": memory["id"]},
            session_id=memory["source_session_id"],
            run_id=memory["source_run_id"],
        )
        return {"memory": memory}

    @router.post("/memories/candidates/{candidate_id}/reject")
    async def reject_memory(candidate_id: str):
        try:
            candidate = memory_store.reject(candidate_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        audit_logger.info(
            "memory.candidate.rejected",
            {"candidate_id": candidate_id},
            session_id=candidate["session_id"],
            run_id=candidate["run_id"],
        )
        return {"candidate": candidate}

    @router.delete("/memories/{memory_id}")
    async def forget_memory(memory_id: str):
        try:
            memory = memory_store.forget(memory_id)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        audit_logger.info(
            "memory.forgotten",
            {"memory_id": memory_id},
            session_id=memory["source_session_id"],
            run_id=memory["source_run_id"],
        )
        memory.pop("embedding_json", None)
        return {"memory": memory}

    @router.get("/approvals")
    async def list_approvals(status: str | None = None, limit: int = 100):
        return {"approvals": approval_service.list(status=status, limit=limit)}

    @router.post("/approvals/{approval_id}/approve")
    async def approve_tool(approval_id: str):
        try:
            approval = approval_service.approve(approval_id)
        except KeyError as exc:
            raise HTTPException(404, "审批不存在") from exc
        except ApprovalNotPending as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"approval": approval}

    @router.post("/approvals/{approval_id}/reject")
    async def reject_tool(approval_id: str):
        try:
            approval = approval_service.reject(approval_id)
        except KeyError as exc:
            raise HTTPException(404, "审批不存在") from exc
        except ApprovalNotPending as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"approval": approval}

    @router.get("/sessions")
    async def list_sessions(limit: int = 30):
        rows = [row for row in session_service.list() if ":task:" not in row["id"]]
        return {"sessions": rows[: max(1, min(limit, 100))]}

    @router.post("/sessions")
    async def create_session():
        return {"session_id": session_service.ensure(title="Web 新对话")}

    @router.get("/sessions/{session_id}")
    async def get_session(session_id: str):
        rows = session_service.message_rows(session_id)
        if not rows and not any(
            row["id"] == session_id for row in session_service.list()
        ):
            raise HTTPException(404, "Session 不存在")
        traces: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            run_id = row["run_id"]
            if run_id and run_id not in traces:
                traces[run_id] = visible_trace(run_service.events(run_id))
        return {
            "session_id": session_id,
            "messages": [
                {
                    "role": row["role"],
                    "content": row["content"] or "",
                    "created_at": row["created_at"],
                    "run_id": row["run_id"],
                    "trace": (
                        traces.get(row["run_id"], [])
                        if row["role"] == "assistant" and row["content"]
                        else []
                    ),
                }
                for row in rows
                if row["role"] in {"user", "assistant"}
            ],
        }

    @router.patch("/sessions/{session_id}")
    async def update_session(session_id: str, body: SessionUpdateRequest):
        try:
            session = session_service.rename(session_id, body.title)
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"session": session}

    @router.post("/sessions/{session_id}/followup", status_code=202)
    async def enqueue_followup(session_id: str, body: InboxMessageRequest):
        if not session_service.exists(session_id):
            raise HTTPException(404, "Session 不存在")
        agent_inbox.followup(session_id, body.message)
        return {"status": "accepted", "kind": "followup", "session_id": session_id}

    @router.post("/sessions/{session_id}/steer", status_code=202)
    async def enqueue_steer(session_id: str, body: InboxMessageRequest):
        if not session_service.exists(session_id):
            raise HTTPException(404, "Session 不存在")
        agent_inbox.steer(session_id, body.message)
        return {"status": "accepted", "kind": "steer", "session_id": session_id}

    @router.post("/sessions/{session_id}/fork", status_code=201)
    async def fork_session(session_id: str, body: SessionForkRequest):
        try:
            fork_id = session_service.fork(
                session_id,
                title=body.title,
                up_to_message_id=body.up_to_message_id,
            )
        except KeyError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {
            "session_id": fork_id,
            "source_session_id": session_id,
            "message_count": len(session_service.message_rows(fork_id)),
        }

    @router.get("/runs")
    async def list_runs(
        limit: int = 20, status: str | None = None, agent: str | None = None
    ):
        rows = run_service.list(limit=limit, status=status, agent_name=agent)
        return {
            "runs": [
                {
                    **row,
                    "metrics": run_service.metrics(
                        row["id"], include_children=row.get("root_run_id") == row["id"]
                    ),
                }
                for row in rows
            ]
        }

    @router.get("/runs/{run_id}")
    async def get_run(run_id: str):
        run = run_service.get(run_id)
        if not run:
            raise HTTPException(404, "Run 不存在")
        root_run_id = run.get("root_run_id") or run_id
        tasks = agent_task_store.list_for_root(root_run_id)
        return {
            "run": run,
            "children": run_service.children(run_id),
            "tasks": tasks,
            "worker_metrics": [
                {
                    "task_id": task["id"],
                    "assigned_agent": task["assigned_agent"],
                    "status": task["status"],
                    "error": task["error"],
                    "child_run_id": task["child_run_id"],
                    "metrics": (
                        run_service.metrics(task["child_run_id"])
                        if task["child_run_id"]
                        else None
                    ),
                }
                for task in tasks
            ],
            "metrics": run_service.metrics(
                run_id, include_children=root_run_id == run_id
            ),
            "events": run_service.events(run_id),
            "trace": visible_trace(run_service.events(run_id)),
        }

    @router.get("/requests/{request_id}/events")
    async def request_events(request_id: str, after_id: int = 0):
        runs = run_service.runs_for_request(request_id)
        if not runs and request_id not in request_task_service.tasks:
            raise HTTPException(404, "Request 不存在")
        events = run_service.events_for_request(request_id, after_id=after_id)
        return {
            "request_id": request_id,
            "events": events,
            "cursor": events[-1]["id"] if events else after_id,
            "running": request_id in request_task_service.tasks,
            "runs": runs,
        }

    return router
