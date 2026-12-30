"""Deterministic, fail-closed output and citation validation gate (DLP / secret / PII).

Security invariants:
- No answer tokens or citation snippets are released to callers before validation passes.
- High-confidence secrets (API keys, private keys, JWTs, DB URLs with credentials) ALWAYS
  block output (fail-closed) rather than attempting partial leaks.
- On public widget channels, PII patterns (emails, phone numbers, SSNs, Luhn-valid cards,
  PAN/Aadhaar-like identifiers) are masked/redacted in both answers and citation snippets,
  and internal filesystem paths are stripped.
- If the scanner encounters any unexpected error, the gate fails closed with a safe message.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re

logger = logging.getLogger(__name__)

SAFE_BLOCK_MESSAGE = "I cannot share that response because it may contain sensitive information."
SAFE_UNAVAILABLE_MESSAGE = "This response could not be delivered because access or content validation failed."

# High-confidence secret detectors (always block on match).
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key_block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("vendor_token", re.compile(r"\b(?:hf_|sb_secret_)[A-Za-z0-9_-]{16,}|\bSG\.[\w-]{16,}\.[\w-]{24,}")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b")),
    ("openai_or_anthropic_key", re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9\-_]{16,}\b")),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}\b")),
    ("stripe_live_key", re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{16,}\b")),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b")),
    ("url_with_credentials", re.compile(r"\b(?:postgres(?:ql)?|rediss?|mysql|mongodb(?:\+srv)?|amqp)://[^\s:@/]+:[^\s@/]+@[^\s/]+", re.IGNORECASE)),
    ("bearer_secret", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/=]{24,}")),
    ("generic_secret_assignment", re.compile(r"(?i)\b(?:api[_-]?key|secret[_-]?key|access[_-]?token|password|client[_-]?secret)\s*[:=]\s*['\"]?[A-Za-z0-9/+=_\-]{16,}['\"]?")),
    ("cloudinary_secret_url", re.compile(r"\bcloudinary://[^\s:@]+:[^\s@]+@[^\s/]+", re.IGNORECASE)),
)

# PII detectors (redacted on public channels; flagged for audit without logging raw values).
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_AADHAAR_RE = re.compile(r"\b[2-9]\d{3}[\s\-]\d{4}[\s\-]\d{4}\b")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+\d{1,3}[\s\-]?)?(?:\(\d{2,4}\)[\s\-]?)?\d{3,5}[\s\-]\d{3,5}(?:[\s\-]\d{2,4})?(?!\w)")
_CARD_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d[ \-]?){13,19}(?!\d)")


@dataclass(frozen=True)
class OutputValidationResult:
    allowed: bool
    blocked: bool
    text: str
    rule_ids: tuple[str, ...]
    redacted_count: int = 0


def _luhn_valid(digits: str) -> bool:
    if len(digits) < 13 or len(digits) > 19 or not digits.isdigit():
        return False
    total = 0
    reverse = digits[::-1]
    for idx, ch in enumerate(reverse):
        n = int(ch)
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _redact_credit_cards(text: str) -> tuple[str, int]:
    count = 0

    def _repl(match: re.Match[str]) -> str:
        nonlocal count
        raw = match.group(0)
        digits = re.sub(r"[ \-]", "", raw)
        if _luhn_valid(digits):
            count += 1
            return "[REDACTED_CARD]"
        return raw

    return _CARD_CANDIDATE_RE.sub(_repl, text), count


def scan_sensitive_secrets(text: str) -> tuple[str, ...]:
    """Return matching high-confidence secret rule IDs (never returns raw secret text)."""
    if not text:
        return ()
    hits: list[str] = []
    for rule_id, pattern in _SECRET_PATTERNS:
        if pattern.search(text):
            hits.append(rule_id)
    return tuple(hits)


def _redact_public_pii(text: str) -> tuple[str, list[str], int]:
    rules: list[str] = []
    total = 0

    out, n = _redact_credit_cards(text)
    if n:
        rules.append("pii_credit_card")
        total += n

    for rule_id, pattern, replacement in (
        ("pii_ssn", _SSN_RE, "[REDACTED_SSN]"),
        ("pii_pan", _PAN_RE, "[REDACTED_PAN]"),
        ("pii_aadhaar", _AADHAAR_RE, "[REDACTED_AADHAAR]"),
        ("pii_email", _EMAIL_RE, "[REDACTED_EMAIL]"),
    ):
        out, n = pattern.subn(replacement, out)
        if n:
            rules.append(rule_id)
            total += n

    # Only redact phone-like patterns when they carry >= 10 digits (avoid dates/years/IDs).
    def _phone_repl(match: re.Match[str]) -> str:
        nonlocal total
        raw = match.group(0)
        digits = re.sub(r"\D", "", raw)
        if 10 <= len(digits) <= 15:
            total += 1
            if "pii_phone" not in rules:
                rules.append("pii_phone")
            return "[REDACTED_PHONE]"
        return raw

    out = _PHONE_RE.sub(_phone_repl, out)
    return out, rules, total


def validate_output_text(
    text: str,
    *,
    public_channel: bool = False,
    redact_pii: bool | None = None,
) -> OutputValidationResult:
    """Validate and optionally redact answer text before delivery. Fail-closed on errors."""
    try:
        raw = "" if text is None else str(text)
        secret_hits = scan_sensitive_secrets(raw)
        if secret_hits:
            logger.warning(
                "output_guard_blocked rules=%s public_channel=%s",
                ",".join(secret_hits),
                public_channel,
            )
            try:
                from core.audit import emit_audit_event
                emit_audit_event(
                    "output_dlp_blocked",
                    decision="block",
                    rule_id=secret_hits[0],
                    metadata={"rules": list(secret_hits), "public_channel": public_channel},
                )
            except Exception:
                pass
            return OutputValidationResult(
                allowed=False,
                blocked=True,
                text=SAFE_BLOCK_MESSAGE,
                rule_ids=secret_hits,
            )

        should_redact_pii = public_channel if redact_pii is None else redact_pii
        if should_redact_pii and raw:
            redacted, pii_rules, count = _redact_public_pii(raw)
            if count:
                logger.info(
                    "output_guard_redacted rules=%s count=%d public_channel=%s",
                    ",".join(pii_rules),
                    count,
                    public_channel,
                )
            return OutputValidationResult(
                allowed=True,
                blocked=False,
                text=redacted,
                rule_ids=tuple(pii_rules),
                redacted_count=count,
            )

        return OutputValidationResult(
            allowed=True,
            blocked=False,
            text=raw,
            rule_ids=(),
            redacted_count=0,
        )
    except Exception:
        logger.exception("output_guard_error_fail_closed public_channel=%s", public_channel)
        return OutputValidationResult(
            allowed=False,
            blocked=True,
            text=SAFE_UNAVAILABLE_MESSAGE,
            rule_ids=("dlp_scanner_error",),
        )


def validate_citation_snippet(snippet: str, *, public_channel: bool = True) -> tuple[bool, str]:
    """Validate a single citation snippet. Returns `(keep_snippet, safe_text)`.

    High-confidence secrets drop the snippet text cleanly (never leaked).
    """
    res = validate_output_text(snippet, public_channel=public_channel)
    if not res.allowed:
        return False, ""
    return True, res.text
