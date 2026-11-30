FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY bot/ bot/
COPY handlers/ handlers/
COPY database/ database/
COPY models/ models/
COPY services/ services/
COPY data/ data/
RUN mkdir -p runtime .vkbottle && chown 10001:10001 runtime .vkbottle
USER 10001:10001
CMD ["python", "-m", "bot"]
