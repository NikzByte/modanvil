FROM python:3.12-slim

WORKDIR /app

COPY server/requirements.txt ./server/requirements.txt
RUN pip install --no-cache-dir -r server/requirements.txt

COPY src/ai ./src/ai
COPY src/database/models.py ./src/database/models.py
COPY src/database/__init__.py ./src/database/__init__.py
COPY server ./server

ENV PYTHONPATH=/app/src:/app
ENV PORT=8080
EXPOSE 8080

CMD ["sh", "-c", "uvicorn server.ai_proxy:app --host 0.0.0.0 --port ${PORT:-8080}"]
