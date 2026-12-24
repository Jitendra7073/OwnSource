FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HF_HOME=/models
RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0 libgomp1 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /app/requirements.txt
# Install CPU-only PyTorch/torchvision in their own cached layer (avoids ~2+ GB CUDA/NVIDIA wheels).
RUN pip install --no-cache-dir torch torchvision --index-url https://download.pytorch.org/whl/cpu
RUN pip install --no-cache-dir -r requirements.txt
COPY . /app
ENV PYTHONPATH=/app
RUN useradd --uid 10001 --create-home rag && mkdir -p /storage /models && chown -R rag:rag /storage /models /app
USER rag
CMD ["uvicorn", "api.app:app", "--host", "0.0.0.0", "--port", "8000"]
