FROM python:3.12-slim@sha256:b18b261e1b4974b4f321451ad5251ded85abb22c2b8b262da527dda1d031ab30 AS av-build
# PyAV built against Debian's FFmpeg rather than its PyPI wheel: the wheel carries
# its own FFmpeg, x264, x265, gnutls, gmp and nettle builds, whose exact source we
# could not publish beside the image. Debian's libraries come with their source in
# dethrottled-sources (scripts/collect_sources.py). PyAV 16.1 is the newest that
# builds on trixie's FFmpeg 7.1; faster-whisper needs av>=11.
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential pkg-config \
         libavformat-dev libavcodec-dev libavdevice-dev libavutil-dev libavfilter-dev \
         libswscale-dev libswresample-dev \
    && pip wheel --no-cache-dir --no-deps --no-binary av av==16.1.0 -w /wheels

FROM python:3.12-slim@sha256:b18b261e1b4974b4f321451ad5251ded85abb22c2b8b262da527dda1d031ab30
WORKDIR /app
COPY --from=av-build /wheels /wheels
RUN apt-get update \
    && apt-get install -y --no-install-recommends libavformat61 libavcodec61 libavdevice61 \
         libavutil59 libavfilter10 libswscale8 libswresample5 \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir /wheels/av-16.1.0-*.whl fastapi==0.121.3 uvicorn==0.38.0 \
         faster-whisper==1.2.1 \
    && rm -rf /wheels \
    && python -c "import av, pathlib; assert not list(pathlib.Path(av.__file__).parent.parent.glob('av.libs'))" \
    && useradd --create-home --uid 10003 mediaworker \
    && mkdir /models && chown mediaworker:mediaworker /models
COPY media-worker/service.py media-worker/transcribe.py ./
COPY workers/runtime.py ./
USER mediaworker
ENV WHISPER_MODEL=small
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:19889/health',timeout=3)"
EXPOSE 19889
CMD ["uvicorn", "service:app", "--host", "0.0.0.0", "--port", "19889"]
