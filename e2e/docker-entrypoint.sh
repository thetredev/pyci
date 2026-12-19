#!/bin/sh
# Entrypoint of the runner image: write config.toml from the environment, then run `pyci-runner`.
# `docker run <image> run` (the default) polls; any other arguments go to `pyci-runner` as they are.
set -eu

CONFIG="${PYCI_CONFIG:-/etc/pyci/config.toml}"
/opt/pyci/bin/python /usr/local/lib/pyci/render_config.py "$CONFIG"
# A runner that spawns containers on the engine of its host (docker socket mounted in) has to give that engine a path
# to its `pyci` package that exists on the host: PYCI_CONTAINER_PYCI_DIR, normally on a directory shared with the host.
if [ -n "${PYCI_CONTAINER_PYCI_DIR:-}" ]; then
    SOURCE="$(/opt/pyci/bin/python -c 'import os, pyci; print(os.path.dirname(pyci.__file__))')"
    rm -rf "$PYCI_CONTAINER_PYCI_DIR"
    mkdir -p "$(dirname "$PYCI_CONTAINER_PYCI_DIR")"
    cp -a "$SOURCE" "$PYCI_CONTAINER_PYCI_DIR"
fi
exec pyci-runner --config "$CONFIG" "$@"
