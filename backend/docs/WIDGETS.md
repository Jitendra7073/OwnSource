# Embeddable RAG Chatbot Widget System

This document describes the architecture, API contracts, security model, environment configuration, and integration instructions for the centrally managed, dynamic, embeddable RAG chatbot widget system.

## Architecture Overview

RAG Studio uses a **lightweight vanilla JS loader (`loader.js`) + dynamically sized cross-origin iframe (`frame.html` / `widget.js` / `widget.css`)**:

- **Zero host dependencies**: External sites install a single async `<script>` tag pointing to `/widget/v1/loader.js` with `data-widget-id="wgt_..."`.
- **Full CSS & JS isolation**: Both the floating launcher and the chat interface render inside a cross-origin iframe with strict `sandbox` attributes and inline `!important` positioning styles controlled by `loader.js`.
- **Exact preview parity**: The dashboard Live Preview (`/widget/v1/preview`) loads the exact same `widget.js` and `widget.css` bundle as external websites, receiving live draft configuration updates via origin-verified `postMessage`.
- **Dynamic updates without reinstalling**: Changes saved to draft remain private. Publishing atomically snapshots `draft_config -> published_config`, bumps `published_version`, records history in `widget_config_versions`, and invalidates the server cache immediately.
- **Shared RAG pipeline**: Visitor messages invoke the same `services/rag_service.py` pipeline used by Studio chat (query rewriting, intent routing, exact cosine `pgvector` search, Gemini LLM generation, and SSE streaming) using pre-filtered active `widget_documents`.
- **Isolated visitor threads**: Visitor conversations reuse `chat_threads` and `chat_messages` tagged with `source='widget'`, while Studio queries strictly filter `source='studio'`.

## Environment Configuration (`backend/.env`)

| Variable | Default | Purpose |
| --- | --- | --- |
| `PUBLIC_API_BASE_URL` | `http://127.0.0.1:8000` | Public HTTPS base URL of the FastAPI gateway used by the widget iframe |
| `PUBLIC_WIDGET_BASE_URL` | `PUBLIC_API_BASE_URL` | Public HTTPS origin serving `/widget/v1/loader.js`, `widget.js`, `widget.css`, and `/widget/v1/frame/*` |
| `WIDGET_HMAC_SECRET` | *(fallback to `SUPABASE_JWT_SECRET`)* | Secret key for HMAC-SHA256 hashing of visitor IP addresses (generate with `python -c "import secrets; print(secrets.token_hex(32))"`) |
| `WIDGET_SESSION_TTL_SEC` | `86400` | Visitor session lifetime in seconds (24h default) |
| `WIDGET_ANSWER_CONCURRENCY` | `4` | Dedicated per-process semaphore limit for widget LLM calls (isolated from Studio `ANSWER_CONCURRENCY`) |
| `WIDGET_CONFIG_CACHE_TTL_SEC` | `30` | In-memory TTL cache for published widget runtime records (invalidated immediately on write) |

## Integration Examples

### Plain HTML
```html
<script
  src="https://your-platform.example.com/widget/v1/loader.js"
  data-widget-id="wgt_YOUR_PUBLIC_ID"
  async>
</script>
```

### React
```tsx
import { useEffect } from "react";

export function RagChatWidget() {
  useEffect(() => {
    const id = "wgt_YOUR_PUBLIC_ID";
    if (document.querySelector(`script[data-widget-id="${id}"]`)) return;
    const s = document.createElement("script");
    s.src = "https://your-platform.example.com/widget/v1/loader.js";
    s.dataset.widgetId = id;
    s.async = true;
    document.body.appendChild(s);
    return () => {
      (window as any).RagStudioWidget?.destroy?.(id);
      s.remove();
    };
  }, []);
  return null;
}
```

### Next.js (`app/layout.tsx`)
```tsx
import Script from "next/script";

<Script
  src="https://your-platform.example.com/widget/v1/loader.js"
  data-widget-id="wgt_YOUR_PUBLIC_ID"
  strategy="afterInteractive"
/>
```

### Programmatic Control
```js
window.RagStudioWidget?.open("wgt_YOUR_PUBLIC_ID");
window.RagStudioWidget?.close("wgt_YOUR_PUBLIC_ID");
window.RagStudioWidget?.toggle("wgt_YOUR_PUBLIC_ID");
window.RagStudioWidget?.destroy("wgt_YOUR_PUBLIC_ID");
```

## Host Website Content Security Policy (CSP)

If your website enforces a strict CSP, allow the platform origin:

```http
script-src 'self' https://your-platform.example.com;
frame-src  'self' https://your-platform.example.com;
connect-src 'self' https://your-platform.example.com;
```

## Security Controls & Known Limitations

- **Authoritative browser enforcement**: `/widget/v1/frame/{public_id}` sends a dynamically generated CSP `frame-ancestors` directive containing only normalized enabled `widget_origins` (plus `http://localhost:*` / `http://127.0.0.1:*` only when `allow_localhost_dev=true`).
- **Live session invalidation**: Removing/disabling an origin, toggling `allow_localhost_dev` off, disabling, or revoking a widget immediately invalidates active sessions on the next API request.
- **No secrets in public assets**: Public widget IDs (`wgt_...`) are identifiers, not credentials. Visitor session tokens (`wgs_...`) are CSPRNG-generated, stored ONLY as SHA-256 hashes in PostgreSQL, and short-lived.
- **Residual limitation of domain allowlisting**: Non-browser HTTP clients can forge `Origin`, `Referer`, or `parent_origin` headers. Always keep per-widget rate limits (`rate_limit_rpm`) appropriately tuned; the backend additionally enforces per-session, per-IP, and per-owner token buckets plus strict payload bounds and prompt-injection delimiters.
- **Third-party storage restrictions**: When browser privacy settings block iframe storage, `loader.js` gracefully bridges only the opaque short-lived session token to the host origin (when `persistence` is `local` or `session`), falling back to in-memory session state if all storage is disabled.
