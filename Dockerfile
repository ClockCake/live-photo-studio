FROM python:3.12-slim-trixie

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --shell /usr/sbin/nologin studio

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY --chown=studio:studio server.py converter.py photo_input.py openai_animation.py bailian_video.py telegram_stickers.py ./
COPY --chown=studio:studio dist ./dist
COPY --chown=studio:studio ios ./ios

USER studio
EXPOSE 3000
CMD ["sh", "-c", "exec python -m uvicorn server:app --host 0.0.0.0 --port \"${PORT:-3000}\" --no-access-log"]
