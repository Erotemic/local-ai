FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY sprite_refine.py server.py ./
CMD ["sh", "-c", "exec uvicorn server:app --host \"$SPRITE_REFINE_BIND\" --port \"$SPRITE_REFINE_PORT\""]
