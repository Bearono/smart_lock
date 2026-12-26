FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS dlib-builder
ENV DEBIAN_FRONTEND=noninteractive CMAKE_BUILD_PARALLEL_LEVEL=2
RUN sed -i 's|http://deb.debian.org|https://deb.debian.org|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get -o Acquire::Retries=3 update \
    && apt-get -o Acquire::Retries=3 install -y --no-install-recommends cmake make g++ \
    && rm -rf /var/lib/apt/lists/*
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"
RUN pip install --no-cache-dir setuptools==84.2.1 wheel==0.46.2
RUN pip wheel --no-cache-dir --no-build-isolation --no-deps --wheel-dir /wheels dlib==20.0.1

FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"
# The runtime contains no compiler, GUI toolkit or device-specific driver.
COPY --from=dlib-builder /wheels /wheels
RUN pip install --no-cache-dir --no-index /wheels/*.whl && rm -rf /wheels
RUN pip install --no-cache-dir setuptools==84.2.1 wheel==0.46.2
RUN pip install --no-cache-dir --no-build-isolation numpy==1.26.4 opencv-python-headless==4.11.0.86 Flask==3.1.3 requests==2.34.2 urllib3==2.8.0 certifi==2026.10.23 Werkzeug==3.1.9 cryptography==50.0.1 spake2==0.9 gunicorn==26.2.0 face-recognition-models==0.3.0 click==8.5.0
RUN groupadd -g 10001 smartlock && useradd -u 10001 -g smartlock smartlock && mkdir /data && chown smartlock:smartlock /data
WORKDIR /app
COPY packages/smartlock_protocol /opt/smartlock_protocol
RUN pip install --no-cache-dir --no-deps /opt/smartlock_protocol && pip check
COPY apps/device/*.py /app/
COPY apps/device/cv/code/*.py /app/cv/code/
COPY apps/device/tests /app/tests
COPY tools/device_smoke.py /app/device_smoke.py
USER 10001:10001
CMD ["gunicorn", "--no-control-socket", "--config", "/app/gunicorn.conf.py", "--bind", "0.0.0.0:5000", "--workers", "1", "--threads", "2", "--timeout", "60", "--access-logfile", "-", "app:app"]
