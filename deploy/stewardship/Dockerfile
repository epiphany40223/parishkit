# The default (last) stage is the application image that releases ship. The
# tests stage adds the development tools for the few tests that run inside
# the image (test_compose.IMAGE_TESTS, through compose.development.yaml's
# tests service) and is never released (#2494, #2790).
FROM python:3.12.16-slim-trixie@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b AS application

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
# The backup profile dumps the PostgreSQL 18 service with the matching client,
# which Debian trixie does not carry: take it from the PostgreSQL project's
# repository, pinned by version, with the signing key checked by digest. That
# repository keeps only the newest build per major version, so this pin and
# the postgres:18.7 server digest in runtime_topology.py move together when a
# new build is published; until then the build fails with "version not found".
# CI runners occasionally fail to resolve www.postgresql.org or reach the pgdg
# mirror, so the key download and the pgdg apt calls retry transient errors;
# the digest check still verifies whatever download finally succeeds.
# The base image is pinned by digest, but Debian publishes security fixes
# days before the official image is rebuilt (openssl 3.5.10 for
# CVE-2026-107493 was the first), and the
# security scan fails on any fixed High finding. So the build first takes the
# published updates of the packages the base already has (no new packages),
# before the pgdg repository is added (#2692). Released images are built once
# and pinned by digest, so what ships stays traceable.
RUN apt-get -o Acquire::Retries=5 update \
    && apt-get -o Acquire::Retries=5 upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && curl --retry 5 --retry-all-errors --retry-delay 3 --connect-timeout 20 \
        -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc -o /usr/share/keyrings/pgdg.asc \
    && echo "0144068502a1eddd2a0280ede10ef607d1ec592ce819940991203941564e8e76  /usr/share/keyrings/pgdg.asc" | sha256sum -c - \
    && echo "deb [signed-by=/usr/share/keyrings/pgdg.asc] https://apt.postgresql.org/pub/repos/apt trixie-pgdg main" > /etc/apt/sources.list.d/pgdg.list \
    && apt-get -o Acquire::Retries=5 update \
    && apt-get -o Acquire::Retries=5 install -y --no-install-recommends postgresql-client-18=18.7-1.pgdg13+5 \
    && apt-get purge -y --auto-remove curl \
    && rm -rf /var/lib/apt/lists/*
COPY requirements/stewardship.txt requirements/stewardship-build.txt requirements/
# Only Stewardship's own runtime lock: no development, Sync or Slack tools.
RUN python -m pip install --no-cache-dir -r requirements/stewardship-build.txt \
    && python -m pip install --no-cache-dir -r requirements/stewardship.txt
COPY pyproject.toml README.md ./
# Immutable freshness evidence is separate from every live test fixture mount.
COPY pyproject.toml README.md .dockerignore baked-build-inputs/
COPY requirements/stewardship.txt requirements/stewardship-build.txt baked-build-inputs/requirements/
COPY deploy/stewardship/Dockerfile deploy/stewardship/Dockerfile.dockerignore baked-build-inputs/deploy/stewardship/
COPY src/ src/
# Editable metadata points at /app/src, the only live-code development mount.
RUN python -m pip install --no-cache-dir --no-deps --no-build-isolation -e . \
    && groupadd --gid 10001 parishkit \
    && useradd --uid 10001 --gid 10001 --no-create-home parishkit
# The host files (#3473): the upgrade's host half, the image clean-up script
# and the "is anything running" query, so the copies a host takes out of a
# verified image are signed with it. The image itself runs none of them.
# Root's and read-only, with modes set here, whatever the checkout's umask.
# No command runs after the copies, so nothing an earlier step installed can
# change them; the directories come first, since COPY --chmod would give ones
# it makes the files' mode too. After the source's slow layers, so a change
# to one of these files keeps the application's cached.
# With the directories, the updater's zipapp (#3582), which a running updater
# takes out of a verified image to update itself (host-tooling spec, HT-R-049):
# built from this source with its Stewardship version (version.py, which
# release.yml holds to the tag) and the build tool's fixed earliest time, so
# the same source gives the same bytes and release_host_files.py can compare
# them with a rebuild.
RUN install -d -m 0755 /usr/local/share/parishkit-stewardship /usr/local/share/parishkit-stewardship/host \
    && version="$(python -c 'import runpy; print(runpy.run_path("src/parishkit/stewardship/version.py")["VERSION"])')" \
    && SOURCE_DATE_EPOCH=315532800 python -m parishkit.stewardship.host.tools parishkit-stewardship-update \
        --release "${version}" --out /usr/local/share/parishkit-stewardship/host/parishkit-stewardship-update \
    && chmod 0555 /usr/local/share/parishkit-stewardship/host/parishkit-stewardship-update
COPY --chmod=0555 tools/stewardship-upgrade-host.sh tools/stewardship-prune-images.sh /usr/local/share/parishkit-stewardship/host/
COPY --chmod=0444 tools/stewardship-ops/predeploy.sql /usr/local/share/parishkit-stewardship/host/
USER 10001:10001
EXPOSE 8000
ENTRYPOINT ["pk-stewardship"]
CMD ["service", "--profile", "production", "--service-role", "web"]

# The in-image tests run pytest, so they need the development lock,
# whose pins for every package the application lock shares are identical
# (test_build.py checks), so nothing the application uses is replaced.
FROM application AS tests
USER root
COPY requirements/dev.txt requirements/
COPY requirements/dev.txt baked-build-inputs/requirements/
RUN python -m pip install --no-cache-dir -r requirements/dev.txt
USER 10001:10001

# Last, so a build without --target produces the application image.
FROM application
