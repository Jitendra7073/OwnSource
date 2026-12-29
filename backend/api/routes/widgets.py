"""Authenticated management APIs for centrally managed embeddable RAG widgets."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field

from api.dependencies import CurrentUser, protected
from core.audit import emit_audit_event
from core.config import get_settings
from core.policy import Classification, Principal, ResourceAttributes, authorize
from core.widget_config import default_widget_config_dict, to_public_widget_config, validate_widget_config
from core.widget_security import build_frame_ancestors_csp, normalize_origin_rule
from db import widget_repository
from services.fetch_cache import build_cache_key, fetch_cache
from services.widget_cache import widget_cache

router = APIRouter(prefix="/v1/widgets", tags=["widgets"], dependencies=protected)


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------

class WidgetCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=400)
    system_instructions: str = Field(default="", max_length=2000)
    draft_config: dict | None = None
    document_ids: list[UUID] = Field(default_factory=list, max_length=50)
    retrieval_k: int = Field(default=4, ge=1, le=12)
    allow_localhost_dev: bool = False
    rate_limit_rpm: int = Field(default=30, ge=1, le=300)


class WidgetUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=400)
    system_instructions: str | None = Field(default=None, max_length=2000)
    draft_config: dict | None = None
    document_ids: list[UUID] | None = Field(default=None, max_length=50)
    retrieval_k: int | None = Field(default=None, ge=1, le=12)
    allow_localhost_dev: bool | None = None
    rate_limit_rpm: int | None = Field(default=None, ge=1, le=300)


class WidgetRollbackRequest(BaseModel):
    version: int = Field(ge=1)
    also_update_draft: bool = True


class OriginCreateRequest(BaseModel):
    origin: str = Field(min_length=4, max_length=255)
    label: str = Field(default="", max_length=80)


class OriginUpdateRequest(BaseModel):
    is_enabled: bool | None = None
    label: str | None = Field(default=None, max_length=80)


# ---------------------------------------------------------------------------
# Response helpers
# ---------------------------------------------------------------------------

def _build_integration_payload(row: dict) -> dict:
    settings = get_settings()
    public_id = str(row["public_id"])
    widget_base = settings.public_widget_base_url.rstrip("/")
    api_base = settings.public_api_base_url.rstrip("/")
    loader_url = f"{widget_base}/widget/v1/loader.js"
    frame_url = f"{widget_base}/widget/v1/frame/{public_id}"
    preview_url = f"{widget_base}/widget/v1/preview"
    origins = row.get("origins") or []
    frame_ancestors = build_frame_ancestors_csp(
        origins, allow_localhost_dev=bool(row.get("allow_localhost_dev"))
    )
    snippet = (
        f'<script\n'
        f'  src="{loader_url}"\n'
        f'  data-widget-id="{public_id}"\n'
        f'  async>\n'
        f'</script>'
    )
    return {
        "public_id": public_id,
        "loader_url": loader_url,
        "frame_url": frame_url,
        "preview_url": preview_url,
        "api_base_url": api_base,
        "script_snippet": snippet,
        "csp_recommendations": {
            "script_src": widget_base,
            "frame_src": widget_base,
            "connect_src": api_base,
            "frame_ancestors": frame_ancestors,
        },
        "react_snippet": (
            'import { useEffect } from "react";\n\n'
            "export function RagChatWidget() {\n"
            "  useEffect(() => {\n"
            '    if (document.querySelector(\'script[data-widget-id="' + public_id + '"]\')) return;\n'
            '    const s = document.createElement("script");\n'
            f'    s.src = "{loader_url}";\n'
            f'    s.dataset.widgetId = "{public_id}";\n'
            "    s.async = true;\n"
            "    document.body.appendChild(s);\n"
            "    return () => {\n"
            f'      window.RagStudioWidget?.destroy?.("{public_id}");\n'
            "      s.remove();\n"
            "    };\n"
            "  }, []);\n"
            "  return null;\n"
            "}\n"
        ),
        "nextjs_snippet": (
            'import Script from "next/script";\n\n'
            "// Place inside your root layout.tsx body\n"
            "<Script\n"
            f'  src="{loader_url}"\n'
            f'  data-widget-id="{public_id}"\n'
            '  strategy="afterInteractive"\n'
            "/>"
        ),
    }


def _format_widget(row: dict) -> dict:
    draft = validate_widget_config(row.get("draft_config") or default_widget_config_dict()).model_dump()
    published_raw = row.get("published_config")
    published = validate_widget_config(published_raw).model_dump() if published_raw else None
    return {
        "id": str(row["id"]),
        "public_id": str(row["public_id"]),
        "name": row["name"],
        "description": row.get("description") or "",
        "system_instructions": row.get("system_instructions") or "",
        "status": row["status"],
        "is_enabled": bool(row["is_enabled"]),
        "revoked_at": row.get("revoked_at"),
        "draft_config": draft,
        "draft_config_resolved": to_public_widget_config(draft),
        "published_config": published,
        "published_version": int(row.get("published_version") or 0),
        "published_at": row.get("published_at"),
        "has_unpublished_changes": bool(published is None or published != draft),
        "retrieval_k": int(row.get("retrieval_k") or 4),
        "allow_localhost_dev": bool(row.get("allow_localhost_dev")),
        "rate_limit_rpm": int(row.get("rate_limit_rpm") or 30),
        "document_ids": [str(d) for d in (row.get("document_ids") or [])],
        "origins": [
            {
                "id": str(o["id"]),
                "origin_pattern": o["origin_pattern"],
                "match_type": o["match_type"],
                "is_dev": bool(o["is_dev"]),
                "is_enabled": bool(o["is_enabled"]),
                "label": o.get("label") or "",
                "created_at": o.get("created_at"),
            }
            for o in (row.get("origins") or [])
        ],
        "integration": _build_integration_payload(row),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _validate_config_or_422(raw: dict | None) -> dict | None:
    if raw is None:
        return None
    try:
        return validate_widget_config(raw).model_dump()
    except Exception as exc:
        raise HTTPException(422, f"Invalid widget configuration: {exc}") from None


# ---------------------------------------------------------------------------
# CRUD & Lifecycle Endpoints
# ---------------------------------------------------------------------------

@router.get("")
def list_widgets(
    user: CurrentUser,
    response: Response,
    include_archived: Annotated[bool, Query()] = False,
):
    def _load_widgets():
        rows = widget_repository.list_widgets(user.user_id, include_archived=include_archived)
        return [
            {
                "id": str(r["id"]),
                "public_id": str(r["public_id"]),
                "name": r["name"],
                "description": r.get("description") or "",
                "status": r["status"],
                "is_enabled": bool(r["is_enabled"]),
                "revoked_at": r.get("revoked_at"),
                "published_version": int(r.get("published_version") or 0),
                "published_at": r.get("published_at"),
                "allow_localhost_dev": bool(r.get("allow_localhost_dev")),
                "document_count": int(r.get("document_count") or 0),
                "origin_count": int(r.get("origin_count") or 0),
                "active_session_count": int(r.get("active_session_count") or 0),
                "primary_color": (r.get("draft_config") or {}).get("appearance", {}).get("primary_color", "#f97316"),
                "launcher_icon": (r.get("draft_config") or {}).get("appearance", {}).get("launcher_icon", "message"),
                "launcher_bg_color": (r.get("draft_config") or {}).get("appearance", {}).get("launcher_bg_color", "#f97316"),
                "launcher_icon_color": (r.get("draft_config") or {}).get("appearance", {}).get("launcher_icon_color", "#ffffff"),
                "display_name": (r.get("draft_config") or {}).get("appearance", {}).get("display_name", r["name"]),
                "updated_at": r.get("updated_at"),
            }
            for r in rows
        ]

    return fetch_cache.fetch(
        namespace="widgets",
        scope=user.user_id,
        key=build_cache_key("list", include_archived),
        loader=_load_widgets,
        response=response,
    )


@router.post("", status_code=201)
def create_widget(user: CurrentUser, body: WidgetCreateRequest):
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Widget name cannot be blank")
    draft = _validate_config_or_422(body.draft_config)
    if draft is None:
        draft = default_widget_config_dict()
        draft["appearance"]["display_name"] = name[:60]
    try:
        row = widget_repository.create_widget(
            user.user_id,
            name=name,
            description=body.description,
            system_instructions=body.system_instructions,
            draft_config=draft,
            document_ids=body.document_ids,
            retrieval_k=body.retrieval_k,
            allow_localhost_dev=body.allow_localhost_dev,
            rate_limit_rpm=body.rate_limit_rpm,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    fetch_cache.invalidate_namespace("widgets", user.user_id)
    return _format_widget(row)


@router.get("/{widget_id}")
def get_widget(user: CurrentUser, widget_id: UUID, response: Response):
    def _load_widget():
        row = widget_repository.get_widget(user.user_id, widget_id)
        if not row:
            return None
        return _format_widget(row)

    payload = fetch_cache.fetch(
        namespace="widgets",
        scope=user.user_id,
        key=f"detail:{widget_id}",
        loader=_load_widget,
        response=response,
    )
    if not payload:
        raise HTTPException(404, "Widget not found")
    return payload


@router.patch("/{widget_id}")
def update_widget(user: CurrentUser, widget_id: UUID, body: WidgetUpdateRequest):
    if body.name is not None and not body.name.strip():
        raise HTTPException(422, "Widget name cannot be blank")
    draft = _validate_config_or_422(body.draft_config)
    try:
        row = widget_repository.update_widget(
            user.user_id,
            widget_id,
            name=body.name,
            description=body.description,
            system_instructions=body.system_instructions,
            draft_config=draft,
            document_ids=body.document_ids,
            retrieval_k=body.retrieval_k,
            allow_localhost_dev=body.allow_localhost_dev,
            rate_limit_rpm=body.rate_limit_rpm,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if not row:
        raise HTTPException(404, "Widget not found")
    widget_cache.invalidate(row["public_id"])
    fetch_cache.invalidate_namespace("widgets", user.user_id)
    return _format_widget(row)


@router.post("/{widget_id}/publish")
def publish_widget(user: CurrentUser, widget_id: UUID):
    if not get_settings().public_widgets_enabled:
        raise HTTPException(
            503,
            "Widget publishing is paused until public-document approval (P1) is enabled. "
            "Set PUBLIC_WIDGETS_ENABLED=true only in isolated non-confidential environments.",
        )
    principal = Principal.personal_user(user.user_id, session_id=user.session_id)
    decision = authorize(
        principal,
        "widget:publish",
        ResourceAttributes(
            resource_id=widget_id,
            tenant_id=user.user_id,
            owner_id=user.user_id,
            classification=Classification.L0_PUBLIC,
        ),
    )
    if not decision.allow:
        emit_audit_event(
            "widget_publish_denied",
            decision="deny",
            principal_hash=principal.fingerprint(),
            tenant_id=user.user_id,
            resource_type="widget",
            resource_id=widget_id,
            rule_id=decision.rule_id,
        )
        raise HTTPException(403, decision.reason)
    try:
        row = widget_repository.publish_widget(user.user_id, widget_id)
    except ValueError as exc:
        emit_audit_event(
            "widget_publish_rejected",
            decision="deny",
            principal_hash=principal.fingerprint(),
            tenant_id=user.user_id,
            resource_type="widget",
            resource_id=widget_id,
            rule_id="PUBLIC_APPROVAL_REQUIRED",
        )
        raise HTTPException(409, str(exc)) from None
    if not row:
        raise HTTPException(404, "Widget not found")
    widget_cache.invalidate(row["public_id"])
    fetch_cache.invalidate_namespace("widgets", user.user_id)
    emit_audit_event(
        "widget_published",
        decision="allow",
        principal_hash=principal.fingerprint(),
        tenant_id=user.user_id,
        resource_type="widget",
        resource_id=widget_id,
        metadata={"published_version": int(row.get("published_version") or 0)},
    )
    return _format_widget(row)


@router.get("/{widget_id}/versions")
def list_versions(user: CurrentUser, widget_id: UUID, response: Response):
    def _load_versions():
        rows = widget_repository.list_widget_versions(user.user_id, widget_id)
        if rows is None:
            raise HTTPException(404, "Widget not found")
        return [
            {
                "id": str(r["id"]),
                "version": int(r["version"]),
                "config": r["config"],
                "published_at": r["published_at"],
            }
            for r in rows
        ]

    return fetch_cache.fetch(
        namespace="widgets",
        scope=user.user_id,
        key=f"versions:{widget_id}",
        loader=_load_versions,
        ttl_sec=60,
        response=response,
    )


@router.post("/{widget_id}/rollback")
def rollback_widget(user: CurrentUser, widget_id: UUID, body: WidgetRollbackRequest):
    if not get_settings().public_widgets_enabled:
        raise HTTPException(
            503,
            "Widget rollback/publishing is paused until public-document approval is enabled.",
        )
    principal = Principal.personal_user(user.user_id, session_id=user.session_id)
    decision = authorize(
        principal,
        "widget:publish",
        ResourceAttributes(
            resource_id=widget_id,
            tenant_id=user.user_id,
            owner_id=user.user_id,
            classification=Classification.L0_PUBLIC,
        ),
    )
    if not decision.allow:
        emit_audit_event(
            "widget_rollback_denied",
            decision="deny",
            principal_hash=principal.fingerprint(),
            tenant_id=user.user_id,
            resource_type="widget",
            resource_id=widget_id,
            rule_id=decision.rule_id,
        )
        raise HTTPException(403, decision.reason)
    try:
        row = widget_repository.rollback_widget_version(
            user.user_id,
            widget_id,
            body.version,
            also_update_draft=body.also_update_draft,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        emit_audit_event(
            "widget_rollback_rejected",
            decision="deny",
            principal_hash=principal.fingerprint(),
            tenant_id=user.user_id,
            resource_type="widget",
            resource_id=widget_id,
            rule_id="PUBLIC_APPROVAL_REQUIRED",
        )
        raise HTTPException(409, str(exc)) from None
    if not row:
        raise HTTPException(404, "Widget not found")
    widget_cache.invalidate(row["public_id"])
    fetch_cache.invalidate_namespace("widgets", user.user_id)
    emit_audit_event(
        "widget_rolled_back",
        decision="allow",
        principal_hash=principal.fingerprint(),
        tenant_id=user.user_id,
        resource_type="widget",
        resource_id=widget_id,
        metadata={"target_version": body.version, "published_version": int(row.get("published_version") or 0)},
    )
    return _format_widget(row)


@router.post("/{widget_id}/enable")
def enable_widget(user: CurrentUser, widget_id: UUID):
    if not get_settings().public_widgets_enabled:
        raise HTTPException(
            503,
            "Enabling public widgets is paused until public-document approval (P1) is enabled.",
        )
    row = widget_repository.set_widget_enabled(user.user_id, widget_id, True)
    if not row:
        raise HTTPException(
            409,
            "Widget cannot be enabled (not found, archived, or revoked — publish again to reactivate a revoked widget)",
        )
    widget_cache.invalidate(row["public_id"])
    fetch_cache.invalidate_namespace("widgets", user.user_id)
    return _format_widget(row)


@router.post("/{widget_id}/disable")
def disable_widget(user: CurrentUser, widget_id: UUID):
    row = widget_repository.set_widget_enabled(user.user_id, widget_id, False)
    if not row:
        raise HTTPException(404, "Widget not found")
    widget_cache.invalidate(row["public_id"])
    fetch_cache.invalidate_namespace("widgets", user.user_id)
    return _format_widget(row)


@router.post("/{widget_id}/revoke")
def revoke_widget(user: CurrentUser, widget_id: UUID):
    row = widget_repository.revoke_widget(user.user_id, widget_id)
    if not row:
        raise HTTPException(404, "Widget not found")
    widget_cache.invalidate(row["public_id"])
    fetch_cache.invalidate_namespace("widgets", user.user_id)
    emit_audit_event("widget_revoked", decision="allow", tenant_id=user.user_id, resource_type="widget", resource_id=widget_id)
    return _format_widget(row)


@router.delete("/{widget_id}")
def delete_widget(
    user: CurrentUser,
    widget_id: UUID,
    permanent: Annotated[bool, Query()] = False,
):
    public_id, ok = widget_repository.delete_widget(user.user_id, widget_id, permanent=permanent)
    if not ok:
        raise HTTPException(404, "Widget not found")
    widget_cache.invalidate(public_id)
    fetch_cache.invalidate_namespace("widgets", user.user_id)
    return {"status": "deleted" if permanent else "archived", "widget_id": str(widget_id)}


@router.get("/{widget_id}/integration")
def get_integration(user: CurrentUser, widget_id: UUID, response: Response):
    def _load_integration():
        row = widget_repository.get_widget(user.user_id, widget_id)
        if not row:
            raise HTTPException(404, "Widget not found")
        return _build_integration_payload(row)

    return fetch_cache.fetch(
        namespace="widgets",
        scope=user.user_id,
        key=f"integration:{widget_id}",
        loader=_load_integration,
        ttl_sec=60,
        response=response,
    )


@router.get("/{widget_id}/analytics")
def get_analytics(user: CurrentUser, widget_id: UUID, response: Response):
    def _load_analytics():
        stats = widget_repository.get_widget_analytics(user.user_id, widget_id)
        if stats is None:
            raise HTTPException(404, "Widget not found")
        return stats

    return fetch_cache.fetch(
        namespace="widgets",
        scope=user.user_id,
        key=f"analytics:{widget_id}",
        loader=_load_analytics,
        ttl_sec=15,
        response=response,
    )


# ---------------------------------------------------------------------------
# Origin Allowlist Endpoints
# ---------------------------------------------------------------------------

@router.get("/{widget_id}/origins")
def list_origins(user: CurrentUser, widget_id: UUID, response: Response):
    def _load_origins():
        rows = widget_repository.list_widget_origins(user.user_id, widget_id)
        if rows is None:
            raise HTTPException(404, "Widget not found")
        return [
            {
                "id": str(o["id"]),
                "origin_pattern": o["origin_pattern"],
                "match_type": o["match_type"],
                "is_dev": bool(o["is_dev"]),
                "is_enabled": bool(o["is_enabled"]),
                "label": o.get("label") or "",
                "created_at": o.get("created_at"),
            }
            for o in rows
        ]

    return fetch_cache.fetch(
        namespace="widgets",
        scope=user.user_id,
        key=f"origins:{widget_id}",
        loader=_load_origins,
        response=response,
    )


@router.post("/{widget_id}/origins", status_code=201)
def add_origin(user: CurrentUser, widget_id: UUID, body: OriginCreateRequest):
    try:
        pattern, match_type, is_dev = normalize_origin_rule(body.origin)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    row, public_id = widget_repository.add_widget_origin(
        user.user_id,
        widget_id,
        origin_pattern=pattern,
        match_type=match_type,
        is_dev=is_dev,
        label=body.label,
    )
    if not row:
        raise HTTPException(404, "Widget not found")
    widget_cache.invalidate(public_id)
    fetch_cache.invalidate_namespace("widgets", user.user_id)
    return {
        "id": str(row["id"]),
        "origin_pattern": row["origin_pattern"],
        "match_type": row["match_type"],
        "is_dev": bool(row["is_dev"]),
        "is_enabled": bool(row["is_enabled"]),
        "label": row.get("label") or "",
        "created_at": row.get("created_at"),
    }


@router.patch("/{widget_id}/origins/{origin_id}")
def update_origin(user: CurrentUser, widget_id: UUID, origin_id: UUID, body: OriginUpdateRequest):
    row, public_id = widget_repository.update_widget_origin(
        user.user_id,
        widget_id,
        origin_id,
        is_enabled=body.is_enabled,
        label=body.label,
    )
    if public_id is None:
        raise HTTPException(404, "Widget not found")
    if not row:
        raise HTTPException(404, "Origin not found or no fields provided")
    widget_cache.invalidate(public_id)
    fetch_cache.invalidate_namespace("widgets", user.user_id)
    return {
        "id": str(row["id"]),
        "origin_pattern": row["origin_pattern"],
        "match_type": row["match_type"],
        "is_dev": bool(row["is_dev"]),
        "is_enabled": bool(row["is_enabled"]),
        "label": row.get("label") or "",
        "created_at": row.get("created_at"),
    }


@router.delete("/{widget_id}/origins/{origin_id}")
def delete_origin(user: CurrentUser, widget_id: UUID, origin_id: UUID):
    deleted, public_id = widget_repository.delete_widget_origin(user.user_id, widget_id, origin_id)
    if public_id is None:
        raise HTTPException(404, "Widget not found")
    if not deleted:
        raise HTTPException(404, "Origin not found")
    widget_cache.invalidate(public_id)
    fetch_cache.invalidate_namespace("widgets", user.user_id)
    return {"status": "deleted", "origin_id": str(origin_id)}
