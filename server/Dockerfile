FROM python:3.12-slim

WORKDIR /app

COPY server/requirements.txt ./server/requirements.txt
RUN pip install --no-cache-dir -r server/requirements.txt

COPY ai ./ai
COPY database/models.py ./database/models.py
COPY database/__init__.py ./database/__init__.py
COPY server ./server

ENV PORT=8080
EXPOSE 8080

CMD ["sh", "-c", "uvicorn server.ai_proxy:app --host 0.0.0.0 --port ${PORT:-8080}"]
