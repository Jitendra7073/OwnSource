"""Owner-isolated DB-backed chat history endpoints: list, create, rename, pin, duplicate, delete."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response

from api.dependencies import CurrentUser, protected
from api.schemas import (
    ChatMessageCreate,
    ChatMessageUpdate,
    ChatRewindRequest,
    ChatThreadCreate,
    ChatThreadRename,
)
from core.policy import filter_authorized_history
from db import repository
from services.fetch_cache import build_cache_key, fetch_cache

router = APIRouter(prefix="/v1/chats", tags=["chats"], dependencies=protected)


@router.get("")
def list_threads(user: CurrentUser, response: Response, limit: Annotated[int, Query(ge=1, le=200)] = 100):
    return fetch_cache.fetch(
        namespace="chats",
        scope=user.user_id,
        key=build_cache_key("list", limit),
        loader=lambda: repository.list_chat_threads(user.user_id, limit=limit),
        response=response,
    )


@router.post("", status_code=201)
def create_thread(user: CurrentUser, body: ChatThreadCreate):
    created = repository.create_chat_thread(user.user_id, title=body.title)
    fetch_cache.invalidate_namespace("chats", user.user_id)
    return created


@router.get("/{thread_id}")
def get_thread(user: CurrentUser, thread_id: UUID, response: Response):
    def _load_thread():
        thread = repository.get_chat_thread_with_messages(user.user_id, thread_id)
        if not thread:
            raise HTTPException(404, "Chat thread not found")
        # F04: Reauthorize any assistant turn carrying source_provenance against active document versions.
        prov_doc_ids = []
        for msg in thread.get("messages") or []:
            for ref in (msg.get("source_provenance") or []):
                if isinstance(ref, dict) and ref.get("document_id"):
                    try:
                        prov_doc_ids.append(UUID(str(ref["document_id"])))
                    except ValueError:
                        continue
        if prov_doc_ids:
            unique_doc_ids = sorted(set(prov_doc_ids), key=str)
            auth_versions = fetch_cache.fetch(
                namespace="documents",
                scope=user.user_id,
                key=build_cache_key("versions", unique_doc_ids),
                loader=lambda: repository.get_document_versions_map(user.user_id, unique_doc_ids),
            )
            thread = {
                **thread,
                "messages": filter_authorized_history(
                    thread["messages"], auth_versions, strict_missing=False
                ),
            }
        # Batch re-sign stored visual asset references across all messages in ONE DB query (fixes N+1).
        from services.asset_service import resign_messages_assets_batch

        return {**thread, "messages": resign_messages_assets_batch(user.user_id, thread.get("messages") or [])}

    return fetch_cache.fetch(
        namespace="chats",
        scope=user.user_id,
        key=f"thread:{thread_id}",
        loader=_load_thread,
        response=response,
    )


@router.patch("/{thread_id}")
def update_thread(user: CurrentUser, thread_id: UUID, body: ChatThreadRename):
    updated = repository.update_chat_thread(
        user.user_id, thread_id, title=body.title, is_pinned=body.is_pinned
    )
    if not updated:
        raise HTTPException(404, "Chat thread not found")
    fetch_cache.invalidate_namespace("chats", user.user_id)
    return updated


@router.post("/{thread_id}/duplicate", status_code=201)
def duplicate_thread(user: CurrentUser, thread_id: UUID):
    duplicated = repository.duplicate_chat_thread(user.user_id, thread_id)
    if not duplicated:
        raise HTTPException(404, "Chat thread not found")
    fetch_cache.invalidate_namespace("chats", user.user_id)
    return duplicated


@router.delete("/{thread_id}")
def delete_thread(user: CurrentUser, thread_id: UUID):
    if not repository.delete_chat_thread(user.user_id, thread_id):
        raise HTTPException(404, "Chat thread not found")
    fetch_cache.invalidate_namespace("chats", user.user_id)
    return {"status": "deleted", "thread_id": thread_id}


@router.post("/{thread_id}/messages", status_code=201)
def append_message(user: CurrentUser, thread_id: UUID, body: ChatMessageCreate):
    from services.asset_service import build_storable_asset_refs

    created = repository.append_chat_message(
        user.user_id,
        thread_id,
        role=body.role,
        content=body.content,
        mode=body.mode,
        error=body.error,
        sources=body.sources,
        assets=build_storable_asset_refs(body.assets),
        source_provenance=body.source_provenance,
        auto_title=body.auto_title,
    )
    if not created:
        raise HTTPException(404, "Chat thread not found")
    fetch_cache.invalidate_namespace("chats", user.user_id)
    return created


@router.patch("/{thread_id}/messages/{message_id}")
def update_message(user: CurrentUser, thread_id: UUID, message_id: UUID, body: ChatMessageUpdate):
    updated = repository.update_chat_message(
        user.user_id,
        thread_id,
        message_id,
        content=body.content,
        feedback=body.feedback,
        error=body.error,
        sources=body.sources,
    )
    if not updated:
        raise HTTPException(404, "Message not found or no fields provided")
    fetch_cache.invalidate_namespace("chats", user.user_id)
    return updated


@router.post("/{thread_id}/rewind")
def rewind_thread(user: CurrentUser, thread_id: UUID, body: ChatRewindRequest):
    result = repository.rewind_chat_thread(
        user.user_id,
        thread_id,
        from_ordinal=body.from_ordinal,
        include_ordinal=body.include_ordinal,
    )
    if not result:
        raise HTTPException(404, "Chat thread not found")
    fetch_cache.invalidate_namespace("chats", user.user_id)
    return result
