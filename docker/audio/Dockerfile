FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv
# Binary source only: the last base digest that bakes the browser under
# /root/.cloakbrowser. Do not bump it past a digest without that tree.
FROM cloakhq/cloakbrowser@sha256:aed89b504a57fdba0173d4e4cd81100206c3426c759acfe3786dfc861185eb35 AS browser-binary
FROM cloakhq/cloakbrowser@sha256:77bdb67e5c139ed8e08982f45128d83490bbb83128fe0d1e7bc6054d0f43cf5c AS base

FROM node:25-alpine@sha256:bdf2cca6fe3dabd014ea60163eca3f0f7015fbd5c7ee1b0e9ccb4ced6eb02ef4 AS web
WORKDIR /workspace
COPY package.json package-lock.json ./
COPY web/package.json web/
RUN npm ci --ignore-scripts --workspace web --include-workspace-root=false
COPY web/ web/
RUN npm run build --workspace web

FROM base AS builder
USER root
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /workspace
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --extra voiceprint --no-install-project
COPY src/ src/
RUN uv sync --frozen --no-dev --extra voiceprint \
    && mkdir -p /workspace/models
RUN curl -fsSL --retry 10 --retry-all-errors --retry-max-time 600 -o /tmp/eres2net-upstream.onnx \
    https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_eres2net_sv_en_voxceleb_16k.onnx \
    && echo "c4947caf150b8502fdd75bbe4089b971ab1ec42e90ee3ba547faca2cde44d9ee  /tmp/eres2net-upstream.onnx" | sha256sum -c - \
    && .venv/bin/python -c "import pathlib; upstream = pathlib.Path('/tmp/eres2net-upstream.onnx').read_bytes(); assert upstream.count(b'\x1a\x062.14.1') == 1; pathlib.Path('/workspace/models/eres2net-voxceleb-en-16k.onnx').write_bytes(upstream.replace(b'\x1a\x062.14.1', b'\x1a\x052.4.1', 1))" \
    && rm /tmp/eres2net-upstream.onnx \
    && echo "c59158379255ad66e161679cca6af8d52d51e389e3224ab7d7a7baae295c2db5  /workspace/models/eres2net-voxceleb-en-16k.onnx" | sha256sum -c -
RUN TIKTOKEN_CACHE_DIR=/workspace/tiktoken .venv/bin/python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')" \
    && echo "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7  /workspace/tiktoken/9b5ad71b2ce5302211f9c61530b329a4922fc6a4" | sha256sum -c -

FROM base AS runtime
USER root
RUN apt-get update && apt-get install -y --no-install-recommends \
    pulseaudio pulseaudio-utils libasound2-plugins ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY --from=browser-binary /root/.cloakbrowser /opt/cloakbrowser-baked
RUN useradd --create-home --uid 1000 twin \
    && cp -a /opt/cloakbrowser-baked /home/twin/.cloakbrowser \
    && ln -s /home/twin/.cloakbrowser/chromium-*/chrome /home/twin/.cloakbrowser/chrome \
    && mkdir -p /home/twin/.cache /home/twin/.config \
    && chown -R twin:twin /home/twin
WORKDIR /workspace
COPY --from=builder /workspace/.venv /workspace/.venv
COPY --from=builder /workspace/src /workspace/src
COPY --from=builder /workspace/models /workspace/models
COPY --from=builder /workspace/tiktoken /opt/tiktoken
COPY --from=web /workspace/web/dist /workspace/web/dist
RUN mkdir -p /workspace/.runtime && chown twin:twin /workspace/.runtime
COPY docker/audio/default.pa /etc/fakeyou/default.pa
COPY docker/audio/daemon.conf /etc/pulse/daemon.conf
COPY docker/audio/asound.conf /etc/asound.conf
COPY --chmod=755 docker/audio/entrypoint.sh /usr/local/bin/fakeyou-entrypoint

# PulseAudio names mirror src/fakeyou/audio.py; keep values in sync.
ENV PATH="/workspace/.venv/bin:$PATH" \
    XDG_RUNTIME_DIR=/tmp/fakeyou-runtime \
    PULSE_SOURCE=meeting_audio.monitor \
    PULSE_SINK=agent_output \
    PYTHONUNBUFFERED=1 \
    TIKTOKEN_CACHE_DIR=/opt/tiktoken \
    CLOAKBROWSER_AUTO_UPDATE=false \
    CLOAKBROWSER_BINARY_PATH=/home/twin/.cloakbrowser/chrome
USER twin
ENTRYPOINT ["/usr/local/bin/fakeyou-entrypoint"]
CMD ["fakeyou", "check"]

FROM runtime AS test
USER root
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --extra voiceprint
USER twin
