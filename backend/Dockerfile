FROM python:3.12-slim AS base
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app
COPY requirements-control.txt constraints-linux.txt /app/
RUN pip install --no-cache-dir -c constraints-linux.txt -r requirements-control.txt && pip check
RUN useradd --uid 10001 --create-home rag && mkdir -p /storage /models && chown rag:rag /storage /models

FROM base AS control
COPY . /app
USER rag
CMD ["python", "-m", "workers.dispatcher"]

FROM base AS runtime
ENV HF_HOME=/models UNSTRUCTURED_DISABLE_NOTICE=1
RUN apt-get update && apt-get install -y --no-install-recommends \
    libglib2.0-0 libgomp1 libmagic1 poppler-utils tesseract-ocr libgl1 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /app/requirements.txt
# Install CPU-only PyTorch/torchvision in their own cached layer (avoids ~2+ GB CUDA/NVIDIA wheels).
RUN pip install --no-cache-dir -c constraints-linux.txt torch==2.16.0+cpu torchvision==0.29.2+cpu --index-url https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir -c constraints-linux.txt -r requirements.txt && pip check
# Pre-install spaCy English model as root so non-root USER rag never hits en_core_web_sm.install.lock PermissionError.
RUN pip install --no-cache-dir https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl
COPY . /app
USER rag
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=3)" || exit 1
CMD ["uvicorn", "api.app:app", "--host", "0.0.0.0", "--port", "8000", "--limit-concurrency", "128", "--timeout-keep-alive", "15", "--timeout-graceful-shutdown", "30"]
