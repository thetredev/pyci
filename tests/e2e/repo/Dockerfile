# A git server for the E2E tests: one bare repository, `pipeline.git`, that holds the test pipeline (ci.py) and can
# be pushed to, so a test can make a new commit and watch the runners pick it up.
FROM alpine:3
RUN apk add --no-cache git git-daemon \
    && adduser -D -u 1000 git
USER git
WORKDIR /home/git
COPY --chown=git ci.py /tmp/seed/ci.py
RUN git config --global user.name pyci-e2e \
    && git config --global user.email e2e@example.invalid \
    && git config --global init.defaultBranch main \
    && git config --global --add safe.directory '*' \
    && git init -q /tmp/seed \
    && git -C /tmp/seed add ci.py \
    && git -C /tmp/seed commit -q -m "test pipeline" \
    && mkdir -p /home/git/srv \
    && git clone -q --bare /tmp/seed /home/git/srv/pipeline.git \
    && rm -rf /tmp/seed
EXPOSE 9418
CMD ["git", "daemon", "--reuseaddr", "--base-path=/home/git/srv", "--export-all", "--enable=receive-pack", "--verbose", "/home/git/srv"]
