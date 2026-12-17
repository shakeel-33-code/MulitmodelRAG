FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 FASTEMBED_CACHE_PATH=/models HF_HOME=/models/huggingface
ARG INSTALL_LOCAL_MODELS=false
COPY requirements.txt requirements-models.txt requirements-constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && if [ "$INSTALL_LOCAL_MODELS" = 'true' ]; then pip install --no-cache-dir -r requirements-models.txt; fi \
    && useradd --create-home --uid 1000 raguser \
    && mkdir -p /models && chmod 1777 /models
COPY ragcore ./ragcore
USER raguser
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready', timeout=4)"
CMD ["uvicorn","ragcore.app:app","--host","0.0.0.0","--port","8000","--limit-concurrency","32","--no-access-log"]
