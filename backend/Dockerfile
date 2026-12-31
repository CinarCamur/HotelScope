FROM python:3.13-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN useradd --create-home --uid 1000 hotelscope
COPY requirements.txt requirements.lock ./
RUN pip install --no-cache-dir --no-deps -r requirements.txt -r requirements.lock && pip check
COPY . .

USER hotelscope
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--no-access-log", "--reload", "--reload-dir", "app"]
