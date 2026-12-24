# Hermes at the commit pinned in versions.lock.yml. The oci-hermes checkout is
# mounted at run time, so editing a plugin never needs a rebuild.
FROM ghcr.io/astral-sh/uv:0.12.3 AS uv
# The Hermes lock file resolves for 3.14 only.
FROM python:3.14-slim
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON=/usr/local/bin/python3.14

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY versions.lock.yml /tmp/versions.lock.yml
RUN commit="$(tr -d '\r' < /tmp/versions.lock.yml | awk '/^hermes:/{h=1;next} h&&/^  commit:/{print $2;exit}')" \
    && git init -q /opt/hermes/src \
    && cd /opt/hermes/src \
    && git fetch -q --depth 1 https://github.com/NousResearch/hermes-agent "$commit" \
    && git checkout -q FETCH_HEAD \
    && uv sync --frozen --no-dev --extra vertex

# The policy layer keeps its own locked venv. The .pth entry goes last on
# sys.path, so the versions Hermes pins win.
COPY pyproject.toml uv.lock /opt/hermes/policy/
RUN cd /opt/hermes/policy \
    && uv sync --frozen --group dev --no-install-project \
    && echo /opt/hermes/policy/.venv/lib/python3.14/site-packages \
        > /opt/hermes/src/.venv/lib/python3.14/site-packages/oci-hermes.pth

RUN useradd --system --create-home --home-dir /home/hermes hermes \
    && install -d -o hermes -g hermes /var/lib/hermes /var/lib/hermes-secretary /opt/hermes-secretary
USER hermes
ENV PATH=/opt/hermes/src/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python", "/repo/deployment/demo/run_demo.py"]
