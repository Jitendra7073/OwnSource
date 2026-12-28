"""Bounded, per-document embedding reuse without dropping duplicate chunks."""

from collections import OrderedDict


CONTEXT_METADATA_KEYS = ("source", "section", "subsection", "topic")


def build_embedding_prefix(metadata: dict | None) -> str:
    """Format generic contextual metadata prepended to a chunk before embedding."""
    meta = metadata or {}
    context = [str(meta.get(key) or "").strip() for key in CONTEXT_METADATA_KEYS]
    return " | ".join(part for part in context if part)


def build_embedding_input(content: str, metadata: dict | None) -> str:
    """Build the exact text passed to the embedding model for one chunk."""
    prefix = build_embedding_prefix(metadata)
    return f"[{prefix}]\n{content}" if prefix else content


def embed_batches(chunks, model, *, batch_size=128):
    if not 1 <= batch_size <= 512:
        raise ValueError("Embedding batch size must be between 1 and 512")
    cache = OrderedDict()
    for offset in range(0, len(chunks), batch_size):
        batch = chunks[offset:offset + batch_size]
        inputs = [build_embedding_input(chunk.page_content, chunk.metadata) for chunk in batch]
        missing = list(dict.fromkeys(text for text in inputs if text not in cache))
        if missing:
            vectors = model.embed_documents(missing)
            if len(vectors) != len(missing):
                raise ValueError("Embedding model returned the wrong number of vectors")
            cache.update(zip(missing, vectors, strict=True))
        vectors = [cache[text] for text in inputs]
        for text in inputs:
            cache.move_to_end(text)
        while len(cache) > 2048:
            cache.popitem(last=False)
        yield offset, batch, vectors
