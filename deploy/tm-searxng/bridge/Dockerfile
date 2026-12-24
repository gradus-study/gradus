FROM python:3.12-slim@sha256:05a994d2344eb364cc186910f4fc8786a38215f39f00d0acc25bff33a08f4177

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

RUN pip install --no-cache-dir flask requests

COPY searxng_bridge.py classifier_prompt.py ./

RUN useradd --create-home --uid 1000 bridge
USER bridge

EXPOSE 5000
CMD ["python", "searxng_bridge.py"]
