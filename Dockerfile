FROM python:3.14-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

COPY requirements.txt ./
RUN pip install -r requirements.txt

COPY counter.py storage.py bot.py ./
COPY tests ./tests
# A failing test fails the build, so a broken change never replaces the running bot.
RUN python -m unittest discover -q

# Non-root user. /app/data is the volume that holds the SQLite database.
RUN useradd --create-home --uid 10001 appuser && mkdir data && chown appuser data
USER appuser

CMD ["python", "bot.py"]
