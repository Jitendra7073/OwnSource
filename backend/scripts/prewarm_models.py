"""Pre-download pinned Hugging Face model weights into HF_HOME (skips duplicate ONNX/TF variants).

Usage:
    python scripts/prewarm_models.py                  # Core runtime models (~337 MB + TableFormer)
    python scripts/prewarm_models.py --with-fallback  # Also cache Unstructured PDF fallback models
    python scripts/prewarm_models.py --check          # Verify cached locally (HF_HUB_OFFLINE=1 safe)

Reads optional `HF_TOKEN` from environment to avoid unauthenticated Hub rate limits.
"""

from __future__ import annotations

import argparse
import os
import sys

# Exact commit SHAs verified against Hugging Face Hub API on 2026-12-29.
# Downloading only the needed weight files avoids ~1.5 GB of unused ONNX/duplicate copies.
PINNED_MODELS: list[tuple[str, str, list[str]]] = [
    (
        "sentence-transformers/all-MiniLM-L6-v2",
        "1110a243fdf4706b3f48f1d95db1a4f5529b4d41",
        ["*.json", "*.txt", "model.safetensors", "1_Pooling/*", "tokenizer*"],
    ),
    (
        "cross-encoder/ms-marco-MiniLM-L-6-v2",
        "233902d25c440f23af6f7d6e94d2946bac0bee0a",
        ["*.json", "*.txt", "model.safetensors", "tokenizer*"],
    ),
    (
        "docling-project/docling-layout-heron",
        "8f39ad3c0b4c58e9c2d2c84a38465abf757272d8",
        ["*.json", "model.safetensors"],
    ),
]

FALLBACK_MODELS: list[tuple[str, str, list[str]]] = [
    (
        "unstructuredio/yolo_x_layout",
        "7680d6f857780bcf8d49916aa2e8881bd49dee3e",
        ["yolox_l0.05.onnx"],
    ),
    (
        "microsoft/table-transformer-structure-recognition",
        "f4d4bdc85c3fe4b1fa49658882a5d38bbdd0f343",
        ["*.json", "model.safetensors"],
    ),
]


MODEL_REVISIONS = {name: revision for name, revision, _ in PINNED_MODELS}


def main() -> int:
    parser = argparse.ArgumentParser(description="Pre-warm pinned Hugging Face models into HF_HOME.")
    parser.add_argument("--with-fallback", action="store_true", help="Include Unstructured PDF fallback models.")
    parser.add_argument("--check", action="store_true", help="Only verify models exist in local cache.")
    args = parser.parse_args()

    from huggingface_hub import snapshot_download

    # Do NOT pass HF_HOME as cache_dir: HF Hub expects `$HF_HOME/hub/models--...`.
    cache_dir = os.getenv("HF_HUB_CACHE") or None
    token = os.getenv("HF_TOKEN") or None
    targets = list(PINNED_MODELS) + (FALLBACK_MODELS if args.with_fallback else [])

    for repo_id, revision, patterns in targets:
        action = "Checking" if args.check else "Downloading"
        print(f"{action} {repo_id}@{revision[:10]} ...", flush=True)
        path = snapshot_download(
            repo_id=repo_id,
            revision=revision,
            allow_patterns=patterns,
            cache_dir=cache_dir,
            token=None if args.check else token,
            local_files_only=args.check,
        )
        print(f"  OK -> {path}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
