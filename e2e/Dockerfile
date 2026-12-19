# syntax=docker/dockerfile:1
#
# A PyCI runner with everything its jobs need: Python 3.15, uv (job venvs and `uv sync`), git (clone, fetch,
# submodules) and the `docker` client (jobs that declare an image run as `docker run`; mount the socket for them).
# The repository to watch and the fleet to join come from the environment, see e2e/render_config.py and
# e2e/runner.env. Build from the repository root:
#
#   docker build -f e2e/Dockerfile -t pyci-runner .

FROM astral/uv:python3.15-alpine3.23 AS build
ARG PYCI_VERSION=0.0.0

ENV SETUPTOOLS_SCM_PRETEND_VERSION=${PYCI_VERSION} \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /src
COPY pyproject.toml versioning.py README.md LICENSE ./
COPY src ./src
RUN uv venv /opt/pyci && uv pip install --python /opt/pyci/bin/python --no-cache .


FROM astral/uv:python3.15-alpine3.23

RUN apk add --no-cache ca-certificates git curl

COPY --from=docker:cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=build /opt/pyci /opt/pyci
COPY e2e/render_config.py /usr/local/lib/pyci/render_config.py
COPY e2e/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

ENV PATH=/opt/pyci/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYCI_BUILDS_DIR=/var/lib/pyci/builds

# Runs and their job logs live in the builds directory, one subdirectory per runner and commit.
RUN <<EOF
set -xe

addgroup -g 1000 pyci
adduser -D -G pyci -u 1000 pyci

mkdir -p /var/lib/pyci/builds /etc/pyci
chown -R pyci:pyci /var/lib/pyci /etc/pyci
chmod +x /usr/local/bin/docker-entrypoint.sh
EOF

USER pyci
WORKDIR /var/lib/pyci
VOLUME /var/lib/pyci/builds
EXPOSE 9000

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["run"]
