# syntax=docker/dockerfile:1
#
# PyCI itself: the `pyci-runner` program (framework, runner and coordinator) and nothing else.
# By default it is the fleet coordinator:
#
#   docker build -t pyci .
#   docker run --rm -p 8080:8080 -v pyci-data:/data pyci
#
# `e2e/Dockerfile` builds on the same sources for a runner that also has git, uv and a container client.

FROM astral/uv:python3.15-alpine3.23 AS build

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /src
COPY pyproject.toml versioning.py README.md LICENSE ./
COPY src ./src
RUN uv venv /opt/pyci && uv pip install --python /opt/pyci/bin/python --no-cache .


FROM python:3.15-alpine3.25

RUN apk add --no-cache py3-uv

COPY --from=build /opt/pyci /opt/pyci
ENV PATH=/opt/pyci/bin:$PATH \
    PYTHONUNBUFFERED=1

RUN <<EOF
set -xe

addgroup -g 1000 pyci
adduser -D -G pyci -u 1000 pyci

mkdir /data
chown -R pyci:pyci /data
EOF

USER pyci
VOLUME /data
EXPOSE 8080

ENTRYPOINT ["pyci-runner"]
CMD ["coordinator", "--host", "0.0.0.0", "--port", "8080", "--data-dir", "/data"]
