# Container for any Docker host (Koyeb, Fly.io, Railway, Google Cloud Run, Hugging Face Docker Spaces...).
# No PyTorch: the model runs on onnxruntime, so the image is small and needs ~150 MB RAM.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PORT=7860
WORKDIR /app

COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY app.py leaf_model.py ./
COPY model/leaf_disease.onnx model/index_to_name.json ./model/
COPY web ./web

# Run as a non-root user (uid 1000 also matches Hugging Face Spaces)
RUN useradd -m -u 1000 user && chown -R user /app
USER user

EXPOSE 7860
CMD gunicorn app:app --bind 0.0.0.0:${PORT} --workers 1 --threads 4 --timeout 120
