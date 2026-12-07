# Reproducible environment for the reviewer.
#   docker build -t paper-reviewer .
#   docker run --rm -e ANTHROPIC_API_KEY -v /path/to/collection:/data:ro -v "$PWD/outputs:/out" paper-reviewer
#   (or -e GEMINI_API_KEY to use Gemini)
# Offline check of a collection (no key needed):
#   docker run --rm -v /path/to/collection:/data:ro paper-reviewer --collection /data --check
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY reviewer ./reviewer
COPY tests ./tests
COPY run_review.py README.md LICENSE ./
RUN python tests/test_offline.py

ENTRYPOINT ["python", "run_review.py"]
CMD ["--collection", "/data", "--out", "/out"]
