FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt pyproject.toml ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 3030 3040

CMD ["python", "-m", "uvicorn", "server:app", "--host", "0.0.0.0", "--port", "3030"]
