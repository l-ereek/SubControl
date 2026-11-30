FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY subcontrol_mvp_backend.py .
COPY www/ ./www/

ENV SUBCONTROL_DB_PATH=/app/data/subcontrol_mvp.db
RUN mkdir -p /app/data

EXPOSE 8000

CMD ["uvicorn", "subcontrol_mvp_backend:app", "--host", "0.0.0.0", "--port", "8000"]
