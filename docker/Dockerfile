# GPUQueue daemon. See docs/installation.md; jobs run inside this container, so extend the image
# with what they need.
#
#   docker build -f docker/Dockerfile -t gpuqueue .

FROM python:3.12-slim-bookworm AS build
RUN pip install --no-cache-dir "uv>=0.5,<1"
WORKDIR /src
ENV UV_PROJECT_ENVIRONMENT=/opt/gpuqueue UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# Dependencies first: they change less often than the code.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY README.md LICENSE NOTICE ./
COPY gpuqueue ./gpuqueue
RUN uv sync --locked --no-dev --no-editable

FROM python:3.12-slim-bookworm
COPY --from=build /opt/gpuqueue /opt/gpuqueue
# Not on the PATH as a whole: jobs that call "python" must not get the daemon's own environment.
RUN ln -s /opt/gpuqueue/bin/gpuqueue /usr/local/bin/gpuqueue \
    && useradd --uid 10001 --home-dir /data --shell /usr/sbin/nologin gpuqueue \
    && install -d -o gpuqueue -g gpuqueue -m 700 /data
USER gpuqueue
# Configuration, database, API key, and logs are all below the home directory.
ENV HOME=/data
WORKDIR /data
VOLUME /data
# All interfaces of the container, which is what makes publishing a port possible. Who can reach it
# is decided by how the port is published.
ENV GPUQUEUE_SERVER__HOST=0.0.0.0 GPUQUEUE_SECURITY__ALLOW_REMOTE_ACCESS=true
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s CMD ["gpuqueue", "status"]
CMD ["gpuqueue", "serve"]
