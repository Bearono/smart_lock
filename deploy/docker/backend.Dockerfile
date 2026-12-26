FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENCV_IO_MAX_IMAGE_PIXELS=4000000
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"
WORKDIR /app
COPY apps/api/requirements.txt apps/api/requirements.lock /app/
RUN pip install --no-cache-dir -r requirements.txt
COPY packages/smartlock_protocol /opt/smartlock_protocol
RUN pip install --no-cache-dir --no-deps /opt/smartlock_protocol && pip check
RUN groupadd -g 10001 smartlock && useradd -u 10001 -g smartlock smartlock && mkdir /data && chown smartlock:smartlock /data
COPY apps/api/app /app/app
COPY apps/api/config.py apps/api/run.py /app/
COPY deploy/backup.py /app/backup.py
RUN --mount=type=bind,source=.,target=/src \
    cd /src/tools && python -c "from package_release import source_digest, source_hashes; print(source_digest(source_hashes()))" > /app/source.sha256
USER 10001:10001
EXPOSE 8000
CMD ["gunicorn", "--no-control-socket", "--bind", "0.0.0.0:8000", "--workers", "2", "--threads", "4", "--timeout", "60", "--access-logfile", "-", "--access-logformat", "source=api status=%(s)s duration_us=%(D)s", "--error-logfile", "-", "run:app"]
