"""Owner-isolated Conversational RAG retrieval & answer generation using the shared rag_service."""

from fastapi import APIRouter

from api.dependencies import CurrentUser, acquire_slot, protected
from api.schemas import AnswerResponse, RetrievalRequest, SourceChunk
from services.rag_service import load_and_prepare_context, retrieve_chunks, run_rag_answer

router = APIRouter(prefix="/v1", tags=["query"], dependencies=protected)


@router.post("/retrieve", response_model=list[SourceChunk])
def retrieve_endpoint(user: CurrentUser, body: RetrievalRequest):
    with acquire_slot("retrieve"):
        _, standalone_query, _, _ = load_and_prepare_context(
            user.user_id, body.question, body.thread_id
        )
        return retrieve_chunks(
            user.user_id, standalone_query, body.document_ids, body.k, apply_cutoff=False
        )


@router.post("/answers", response_model=AnswerResponse)
def answer_endpoint(user: CurrentUser, body: RetrievalRequest):
    with acquire_slot("answer"):
        return run_rag_answer(
            user.user_id,
            body.question,
            body.document_ids,
            body.k,
            thread_id=body.thread_id,
        )
