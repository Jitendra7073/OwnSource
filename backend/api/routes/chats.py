"""Owner-isolated DB-backed chat history endpoints: list, create, rename, pin, duplicate, delete."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query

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

router = APIRouter(prefix="/v1/chats", tags=["chats"], dependencies=protected)


@router.get("")
def list_threads(user: CurrentUser, limit: Annotated[int, Query(ge=1, le=200)] = 100):
    return repository.list_chat_threads(user.user_id, limit=limit)


@router.post("", status_code=201)
def create_thread(user: CurrentUser, body: ChatThreadCreate):
    return repository.create_chat_thread(user.user_id, title=body.title)


@router.get("/{thread_id}")
def get_thread(user: CurrentUser, thread_id: UUID):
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
        auth_versions = repository.get_document_versions_map(user.user_id, list(set(prov_doc_ids)))
        thread = {
            **thread,
            "messages": filter_authorized_history(
                thread["messages"], auth_versions, strict_missing=False
            ),
        }
    return thread


@router.patch("/{thread_id}")
def update_thread(user: CurrentUser, thread_id: UUID, body: ChatThreadRename):
    updated = repository.update_chat_thread(
        user.user_id, thread_id, title=body.title, is_pinned=body.is_pinned
    )
    if not updated:
        raise HTTPException(404, "Chat thread not found")
    return updated


@router.post("/{thread_id}/duplicate", status_code=201)
def duplicate_thread(user: CurrentUser, thread_id: UUID):
    duplicated = repository.duplicate_chat_thread(user.user_id, thread_id)
    if not duplicated:
        raise HTTPException(404, "Chat thread not found")
    return duplicated


@router.delete("/{thread_id}")
def delete_thread(user: CurrentUser, thread_id: UUID):
    if not repository.delete_chat_thread(user.user_id, thread_id):
        raise HTTPException(404, "Chat thread not found")
    return {"status": "deleted", "thread_id": thread_id}


@router.post("/{thread_id}/messages", status_code=201)
def append_message(user: CurrentUser, thread_id: UUID, body: ChatMessageCreate):
    created = repository.append_chat_message(
        user.user_id,
        thread_id,
        role=body.role,
        content=body.content,
        mode=body.mode,
        error=body.error,
        sources=body.sources,
        source_provenance=body.source_provenance,
        auto_title=body.auto_title,
    )
    if not created:
        raise HTTPException(404, "Chat thread not found")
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
    return result
