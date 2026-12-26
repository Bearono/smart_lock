FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"
WORKDIR /app
COPY apps/lock_sim/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd -g 10001 smartlock && useradd -u 10001 -g smartlock smartlock \
    && mkdir /data && chown smartlock:smartlock /data
COPY packages/smartlock_protocol /opt/smartlock_protocol
RUN pip install --no-cache-dir --no-deps /opt/smartlock_protocol && pip check
COPY apps/lock_sim/*.py /app/
COPY apps/lock_sim/static /app/static
USER 10001:10001
CMD ["gunicorn", "--no-control-socket", "--bind", "0.0.0.0:5444", "--workers", "1", "--threads", "2", "--timeout", "15", "--certfile", "/run/tls/server.crt", "--keyfile", "/run/tls/server.key", "service:from_environment()"]
