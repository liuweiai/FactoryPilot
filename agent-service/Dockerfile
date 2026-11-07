FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml ./
COPY src/factorypilot/__init__.py ./src/factorypilot/__init__.py
ARG INSTALL_SEMANTIC=false
RUN --mount=type=cache,target=/root/.cache/pip \
    if [ "$INSTALL_SEMANTIC" = "true" ]; then \
      pip install torch --index-url https://download.pytorch.org/whl/cpu && \
      pip install ".[llm,semantic]"; \
    else pip install ".[llm]"; fi
COPY src ./src
RUN pip install --no-deps .

EXPOSE 8000
CMD ["uvicorn", "factorypilot.main:app", "--host", "0.0.0.0", "--port", "8000"]
