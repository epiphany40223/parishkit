# The ParishKit Sync image (#2209; deployment spec, Release and image).
# Build from the repository root with this file's own ignore file:
#
#   docker build --file deploy/sync/Dockerfile \
#     --build-arg CADDY_IMAGE="$(cat deploy/sync/caddy-image)" \
#     --build-arg VERSION=X.Y.Z --build-arg REVISION="$(git rev-parse HEAD)" .
#
# VERSION must equal src/parishkit/sync/version.py's VERSION (the build
# refuses anything else), so the version label is what --version prints.
#
# Docker picks deploy/sync/Dockerfile.dockerignore over the root
# .dockerignore (Stewardship's), so no Stewardship file is in the context.
# Build with Docker (BuildKit), as CI and the release do: Podman 4.9's
# builder drops src/ under the ignore file's default-deny. The VMs only run
# the image, and the smoke test (smoke.sh) runs it under Podman.

# The builder turns the (Sync and shared) source into a wheel with the
# hash-locked build backend. Nothing from this stage but the wheel, the
# host command and the updater reaches the image.
FROM python:3.12.16-slim-trixie@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1 PIP_ROOT_USER_ACTION=ignore
WORKDIR /build
COPY requirements/sync-build.txt requirements/
RUN python -m pip install --require-hashes -r requirements/sync-build.txt
COPY pyproject.toml README.md ./
COPY src/ src/
ARG VERSION
RUN found="$(python -c 'import runpy; print(runpy.run_path("src/parishkit/sync/version.py")["VERSION"])')" \
    && if [ "${VERSION}" != "${found}" ]; then echo "VERSION=${VERSION} but version.py says ${found}" >&2; exit 1; fi
RUN python -m pip wheel --no-deps --no-build-isolation --wheel-dir /wheels .
# The host command (#2225) and the updater (#2226): the zipapps the
# installer installs as /usr/local/sbin/parishkit-sync and
# /usr/local/sbin/parishkit-sync-update, built from the same source with
# this image's version stamped in. Their timestamps are the build tool's
# fixed earliest (SOURCE_DATE_EPOCH), so the same source and version give
# the same bytes on any machine: the release's record names the updater
# by its sha256.
RUN mkdir /host && export SOURCE_DATE_EPOCH=315532800 PYTHONPATH=src \
    && python -m parishkit.sync.host.tools parishkit-sync --release "${VERSION}" --out /host/parishkit-sync \
    && python -m parishkit.sync.host.tools parishkit-sync-update --release "${VERSION}" --out /host/parishkit-sync-update

# The image: the slim base, Sync's hash-locked runtime dependencies and the
# wheel, with no compiler, build backend or pip left behind, and no console
# script but parishkit-sync (the wheel installs the other tools' too, whose
# code or dependencies are not here). The runtime paths Sync writes
# (runtime.py: the data directory, the keyring) exist and belong to the
# Sync user, so a fresh named volume mounted on one starts with that owner;
# the keyring directory is mode 0700, as the keyring requires. /parishkit
# and its config directory stay root's, so the portal cannot rewrite its
# own bootstrap configuration.
FROM python:3.12.16-slim-trixie@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b
# The base is pinned by digest, but Debian publishes security fixes days
# before the official image is rebuilt (openssl 3.5.10 for CVE-2026-107493
# was the first, #2692), and the security scan fails on any fixed High
# finding. So the shipped stage takes the published updates of the packages
# the base already has: no new packages, and the lists are removed again.
# It sits before the build arguments so its layer caches across versions.
# The build stage ships nothing and is left as it is.
RUN apt-get -o Acquire::Retries=5 update \
    && apt-get -o Acquire::Retries=5 upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*
# The Caddy image (by digest) this Sync image was tested with: the
# installer and updater run exactly that one beside it (deployment spec,
# HTTPS). As a label it is part of the signed image.
ARG CADDY_IMAGE
ARG VERSION
ARG REVISION=""
RUN test -n "${CADDY_IMAGE}" \
    && case "${CADDY_IMAGE}" in *@sha256:*) ;; *) echo "CADDY_IMAGE must name a digest" >&2; exit 1 ;; esac
LABEL org.opencontainers.image.title="ParishKit Sync" \
      org.opencontainers.image.source="https://github.com/epiphany40223/parishkit" \
      org.opencontainers.image.licenses="BSD-3-Clause" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      io.parishkit.sync.caddy-image="${CADDY_IMAGE}"
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore \
    PARISHKIT_ROOT=/parishkit
COPY requirements/sync.txt /tmp/sync.txt
COPY --from=build /wheels/ /tmp/wheels/
RUN python -m pip install --no-cache-dir --require-hashes -r /tmp/sync.txt \
    && python -m pip install --no-cache-dir --no-deps /tmp/wheels/*.whl \
    && python -m pip check \
    && python -m pip uninstall --yes pip \
    && find /usr/local/bin -name 'pk-*' -delete \
    && rm -rf /tmp/sync.txt /tmp/wheels \
    && groupadd --gid 10001 parishkit \
    && useradd --uid 10001 --gid 10001 --no-create-home parishkit \
    && install -d -m 0755 /parishkit /parishkit/config /parishkit/credentials \
    && install -d -o 10001 -g 10001 -m 0755 /parishkit/sync /parishkit/sync/static \
    && install -d -o 10001 -g 10001 -m 0700 /parishkit/credentials/sync-keys
# The host files (#2225): the Podman quadlets, the Caddyfile and the host
# command that the installer and the updater copy out of this image once
# they have verified it, so the units that run a release, and the command
# beside it, are signed with it. Root's, and files 0644 and directories
# 0755 whatever the checkout's umask (COPY --chmod would give the
# directory the files' mode too). The updater (#2226) is beside that
# directory, not in it: the one that runs takes this one alone out, while
# what installs the host files knows each name in the directory.
COPY deploy/sync/Caddyfile deploy/sync/host/ /usr/local/share/parishkit-sync/host/
COPY --from=build /host/parishkit-sync /usr/local/share/parishkit-sync/host/parishkit-sync
COPY --from=build /host/parishkit-sync-update /usr/local/share/parishkit-sync/parishkit-sync-update
RUN chmod -R u=rwX,go=rX /usr/local/share/parishkit-sync
USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["parishkit-sync"]
CMD ["serve"]
