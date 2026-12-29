"""Validated API contracts; bounded values protect worker memory and context size."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator


class IngestionOptions(BaseModel):
    process_images: bool = True
    chunk_size: int = Field(default=1000, ge=200, le=2000)
    chunk_overlap: int = Field(default=200, ge=0, le=500)

    @model_validator(mode="after")
    def check_overlap(self):
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size")
        return self


class YouTubeRequest(IngestionOptions):
    video_id: str = Field(pattern=r"^[A-Za-z0-9_-]{11}$")


class RetrievalRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    document_ids: list[UUID] = Field(min_length=1, max_length=50)
    k: int = Field(default=5, ge=1, le=12)
    thread_id: UUID | None = None

    @model_validator(mode="after")
    def nonempty_question(self):
        self.question = self.question.strip()
        if not self.question:
            raise ValueError("question cannot be blank")
        return self


class RetrievalToggleRequest(BaseModel):
    retrieval_enabled: bool


# --- Bulk Document Operation contracts ---

class SelectionTokenRequest(BaseModel):
    view: Literal["active", "trash"] = "active"
    search: str = Field(default="", max_length=120)
    state: Literal["all", "ready", "pending", "failed"] = "all"


class ExplicitBulkSelection(BaseModel):
    mode: Literal["explicit"]
    document_ids: list[UUID] = Field(min_length=1, max_length=10000)


class AllMatchingBulkSelection(BaseModel):
    mode: Literal["all_matching"]
    selection_token: str = Field(min_length=10, max_length=4096)
    excluded_ids: list[UUID] = Field(default_factory=list, max_length=10000)


class BulkDeleteRequest(BaseModel):
    action: Literal["move_to_trash", "permanent_delete"]
    selection: ExplicitBulkSelection | AllMatchingBulkSelection = Field(discriminator="mode")
    confirmed_count: int | None = Field(default=None, ge=1, le=100000)


class BulkDeleteAccepted(BaseModel):
    operation_id: UUID
    status: str
    total: int
    action: str
    replayed: bool = False
    status_url: str


# --- Auth contracts (Supabase Auth proxy) ---

class AuthSignupRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(default="", max_length=120)

    @model_validator(mode="after")
    def normalize_email(self):
        self.email = self.email.strip().lower()
        if "@" not in self.email or "." not in self.email.split("@", 1)[-1]:
            raise ValueError("Enter a valid email address")
        self.display_name = self.display_name.strip()
        return self


class AuthLoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def normalize_email(self):
        self.email = self.email.strip().lower()
        return self


class AuthRefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=10, max_length=4096)


class AuthOAuthExchangeRequest(BaseModel):
    auth_code: str = Field(min_length=4, max_length=2048)
    code_verifier: str = Field(min_length=43, max_length=128)


# --- Chat contracts ---

class ChatThreadCreate(BaseModel):
    title: str = Field(default="New chat", max_length=120)


class ChatThreadRename(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    is_pinned: bool | None = None

    @model_validator(mode="after")
    def require_field(self):
        if self.title is None and self.is_pinned is None:
            raise ValueError("Provide title and/or is_pinned")
        if self.title is not None:
            self.title = self.title.strip()
            if not self.title:
                raise ValueError("title cannot be blank")
        return self


class ChatMessageCreate(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(default="", max_length=50000)
    mode: Literal["answers", "retrieve"] = "answers"
    error: str = Field(default="", max_length=2000)
    sources: list[dict] = Field(default_factory=list)
    assets: list[dict] = Field(default_factory=list)
    source_provenance: list[dict] = Field(default_factory=list)
    auto_title: str | None = Field(default=None, max_length=120)


class ChatMessageUpdate(BaseModel):
    content: str | None = Field(default=None, max_length=50000)
    feedback: Literal["", "up", "down"] | None = None
    error: str | None = Field(default=None, max_length=2000)
    sources: list[dict] | None = None


class ChatRewindRequest(BaseModel):
    from_ordinal: int = Field(ge=0)
    include_ordinal: bool = False


class JobAccepted(BaseModel):
    document_id: UUID
    job_id: UUID
    status_url: str


class SourceChunk(BaseModel):
    document_id: UUID
    ordinal: int
    content: str
    metadata: dict
    distance: float
    bm25_score: float | None = None
    rrf_score: float | None = None
    dense_rank: int | None = None
    bm25_rank: int | None = None
    rerank_score: float | None = None


class AssetItem(BaseModel):
    asset_id: str
    document_id: str
    document_name: str = "Document"
    asset_type: str = "unknown"
    title: str = "Document visual"
    caption: str = ""
    page: int | None = None
    pages: list[int] = Field(default_factory=list)
    width: int = 0
    height: int = 0
    mime_type: str = "image/png"
    url: str = ""
    download_url: str = ""
    unavailable: bool = False


class AnswerResponse(BaseModel):
    answer: str
    sources: list[SourceChunk]
    assets: list[AssetItem] = Field(default_factory=list)
    source_provenance: list[dict] = Field(default_factory=list)
    rewritten_query: str | None = None
    intent: str = "needs_rag"
