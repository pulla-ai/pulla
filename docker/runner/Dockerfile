# Pulla 单账号云电脑镜像，包含统一 CLI、办公及数据工具。
# docker/runner/build.sh 默认构建含浏览器的 pulla-runner:latest 和轻量版 pulla-runner:slim。
# 包含：
#   - Python 3.12 + uv + 常用办公/数据/网络库（pandas/openpyxl/pypdf/python-docx/Pillow/httpx/bs4/lxml/curl_cffi）
#   - Node.js + npm + 容器内 Playwright Worker（/opt/pulla/browser/worker.mjs）
#   - 常用命令行工具（curl/wget/git/jq/rg/sqlite3/tree/zip/unzip/file/poppler-utils）
#   - 全架构统一 Debian 开源 Chromium + Xvfb :99 + Openbox + dbus-x11 + x11vnc + 中文字体
#   - 与宿主 SDK 同版本的 Linux Claude CLI（/opt/pulla/bin/claude）+ pulla-doctor / pulla-netcheck
ARG BASE_IMAGE=python:3.12-slim
FROM ${BASE_IMAGE}

ARG APT_MIRROR=
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG PIP_EXTRA_INDEX_URL=https://pypi.org/simple
ARG NPM_REGISTRY=https://registry.npmjs.org
ARG INSTALL_BROWSER=1
ARG TARGETARCH

ENV LANG=C.UTF-8 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_INDEX_URL=${PIP_INDEX_URL} \
    PIP_EXTRA_INDEX_URL=${PIP_EXTRA_INDEX_URL} \
    UV_DEFAULT_INDEX=${PIP_INDEX_URL} \
    npm_config_registry=${NPM_REGISTRY} \
    DEBIAN_FRONTEND=noninteractive \
    DISPLAY=:99 \
    TZ=Asia/Shanghai \
    PULLA_BROWSER_WORKER=/opt/pulla/browser/worker.mjs \
    PULLA_PLAYWRIGHT_MODULE=/opt/pulla/browser/node_modules/playwright-core

# 1. 系统基础工具 + 办公/PDF 工具 + Node + 虚拟桌面依赖
RUN set -eux; \
    if [ -n "$APT_MIRROR" ]; then \
      sed -i "s|http://deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/*.sources 2>/dev/null || true; \
      sed -i "s|http://deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list 2>/dev/null || true; \
    fi; \
    printf '%s\n' \
      'Acquire::ForceIPv4 "true";' \
      'Acquire::Retries "5";' \
      'Acquire::http::Timeout "120";' \
      'Acquire::https::Timeout "120";' \
      > /etc/apt/apt.conf.d/99pulla-network; \
    apt-get update; \
    pkgs="ca-certificates curl wget git jq file zip unzip xz-utils sqlite3 procps less tree ripgrep poppler-utils tini nodejs npm tzdata"; \
    if [ "$INSTALL_BROWSER" = "1" ]; then \
      pkgs="$pkgs xvfb x11vnc xauth x11-utils openbox dbus-x11 at-spi2-core libatk-adaptor fonts-liberation fonts-noto-core fonts-noto-cjk fonts-noto-color-emoji"; \
    fi; \
    apt-get install -y --no-install-recommends $pkgs; \
    rm -rf /var/lib/apt/lists/*; \
    mkdir -p /opt/pulla/bin /opt/pulla/browser /opt/pulla/openbox /opt/pulla/chrome-extensions /tmp/.X11-unix; \
    chmod 1777 /tmp /tmp/.X11-unix

# 2. 全架构统一安装 Debian 官方开源 Chromium（公开镜像仅分发开源浏览器）
RUN set -eux; \
    if [ "$INSTALL_BROWSER" = "1" ]; then \
      apt-get update; \
      apt-get install -y --no-install-recommends chromium; \
      chromium --version; \
      rm -rf /var/lib/apt/lists/*; \
      mkdir -p /etc/chromium/policies/managed /etc/opt/chrome/policies/managed; \
      printf '%s\n' '{ "CommandLineFlagSecurityWarningsEnabled": false }' > /etc/chromium/policies/managed/pulla.json; \
      cp /etc/chromium/policies/managed/pulla.json /etc/opt/chrome/policies/managed/pulla.json; \
      chmod 0644 /etc/chromium/policies/managed/pulla.json /etc/opt/chrome/policies/managed/pulla.json; \
    fi

# 3. uv + 常用 Python 办公/数据/网络库
COPY python-seed.txt /opt/pulla/python-seed.txt
RUN set -eux; \
    pip install --no-cache-dir --index-url "$PIP_INDEX_URL" --extra-index-url "$PIP_EXTRA_INDEX_URL" uv; \
    uv pip install --system --no-cache --index-url "$PIP_INDEX_URL" --extra-index-url "$PIP_EXTRA_INDEX_URL" -r /opt/pulla/python-seed.txt

# 4. 容器内 Playwright Worker 与依赖
COPY browser-worker/package.json browser-worker/package-lock.json /opt/pulla/browser/
RUN set -eux; \
    if [ "$INSTALL_BROWSER" = "1" ]; then \
      npm --prefix /opt/pulla/browser ci --omit=dev --registry "$NPM_REGISTRY"; \
      npm cache clean --force; \
    fi
COPY browser-worker/ /opt/pulla/browser/

# 5. Openbox 配置、通用 stealth 扩展、libnss-wrapper（支持任意非 root UID 启动 dbus-daemon）、自检工具与 Claude CLI
RUN set -eux; \
    apt-get update; \
    apt-get install -y --no-install-recommends libnss-wrapper; \
    rm -rf /var/lib/apt/lists/*
COPY openbox-rc.xml /opt/pulla/openbox/rc.xml
COPY chrome-extensions /opt/pulla/chrome-extensions
COPY entrypoint.sh /opt/pulla/bin/pulla-entrypoint
COPY doctor.py /usr/local/bin/pulla-doctor
COPY netcheck.py /usr/local/bin/pulla-netcheck
COPY ${TARGETARCH}/claude /opt/pulla/bin/claude
COPY ${TARGETARCH}/claude.version /opt/pulla/bin/claude.version

RUN set -eux; \
    chmod 0755 /opt/pulla/bin/claude /opt/pulla/bin/pulla-entrypoint /usr/local/bin/pulla-doctor /usr/local/bin/pulla-netcheck; \
    chmod -R a+rX /opt/pulla; \
    /opt/pulla/bin/claude --version

LABEL pulla.runner=1 pulla.browser=${INSTALL_BROWSER}
ENTRYPOINT ["/usr/bin/tini", "--", "/opt/pulla/bin/pulla-entrypoint"]
CMD ["sleep", "infinity"]
