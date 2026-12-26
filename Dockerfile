FROM python:3.12-slim-bookworm AS build
WORKDIR /build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1
COPY requirements.txt pyproject.toml README.md LICENSE main.py ./
COPY src/ src/
COPY soxy_store/ soxy_store/
RUN python -m pip install --prefix=/install -r requirements.txt '.[server]'

FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    SOXY_UPDATE_MANAGED=docker \
    PYTHONUNBUFFERED=1
RUN groupadd --gid 10001 reseller \
    && useradd --uid 10001 --gid 10001 --home-dir /app --no-create-home --shell /usr/sbin/nologin reseller \
    && install -d -m 0700 -o 10001 -g 10001 /app/.reseller /var/lib/soxy-store
COPY --from=build /install/ /usr/local/
COPY --from=build /build/main.py /build/LICENSE /build/requirements.txt ./
COPY --from=build /build/src/ src/
RUN chmod -R a+rX /app/src && chmod 0644 /app/main.py /app/LICENSE
USER 10001:10001
RUN python -m pip check && soxy-store --help > /dev/null
CMD ["python", "main.py"]
