FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN python -m pip install --only-binary=:all: --no-cache-dir -r requirements.txt && python -m pip check
COPY app.py inventory.py sessions.py ./
COPY templates/ templates/
COPY static/ static/
USER 10001:10001
EXPOSE 5000
CMD ["python", "app.py"]
