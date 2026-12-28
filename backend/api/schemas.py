"""Validated API contracts; bounded values protect worker memory and context size."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator


class IngestionOptions(BaseModel):
    process_images: bool = False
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
    k: int = Field(default=4, ge=1, le=12)
    thread_id: UUID | None = None

    @model_validator(mode="after")
    def nonempty_question(self):
        self.question = self.question.strip()
        if not self.question:
            raise ValueError("question cannot be blank")
        return self


class RetrievalToggleRequest(BaseModel):
    retrieval_enabled: bool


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


class AnswerResponse(BaseModel):
    answer: str
    sources: list[SourceChunk]
    source_provenance: list[dict] = Field(default_factory=list)
    rewritten_query: str | None = None
    intent: str = "needs_rag"
