FROM python:3.13-slim

RUN useradd -m -u 1000 user
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=user . .
RUN mkdir -p /app/cache/raw /app/cache/reports && chown -R user /app/cache
USER user
ENV PYTHONUNBUFFERED=1 CACHE_DIR=/app/cache
EXPOSE 7860
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "7860"]
