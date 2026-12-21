FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -u 10001 -m tomato && mkdir /data && chown tomato /data
COPY *.py ./
ENV DB_PATH=/data/tomato.db PYTHONDONTWRITEBYTECODE=1
USER tomato
CMD ["sh","-c","exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
