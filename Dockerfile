# One image for the chat page, the API, and the worker. compose.yaml starts all three.
FROM python:3.12.16-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app

# Folders the programs write to. Volumes mounted here keep this owner.
RUN useradd --create-home app \
    && mkdir -p /data .runtime results/traces \
    && chown -R app:app /data .runtime results

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

USER app

# Include the embedding model, so that a new container does not download it.
RUN python -c "from pathlib import Path; \
from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2 as Model; \
Model.DOWNLOAD_PATH = Path('.runtime/embeddings').resolve(); \
Model(preferred_providers=['CPUExecutionProvider'])(['test'])" \
    && rm .runtime/embeddings/onnx.tar.gz

COPY . .

CMD ["python", "scripts/serve_app.py"]
