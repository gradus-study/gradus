FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements/library-search-service.txt /app/requirements.txt
RUN for attempt in 1 2 3; do \
        pip install --no-cache-dir -r /app/requirements.txt && break; \
        [ "$attempt" = 3 ] && exit 1; \
    done
COPY library_search_service /app/library_search_service
RUN useradd --uid 1000 --create-home service \
    && mkdir -p /var/lib/library-search \
    && chown 1000:1000 /var/lib/library-search
USER 1000:1000
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"
CMD ["uvicorn", "library_search_service.app:app", "--host", "0.0.0.0", "--port", "8000"]
