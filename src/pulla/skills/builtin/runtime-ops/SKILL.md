---
name: runtime-ops
title: 运行时与云电脑排查
description: 遇到网络失败、装依赖失败、镜像源或代理问题，或容器重启恢复后要检查环境时加载（注意 pulla-netcheck / pulla-doctor 仅存在于 Docker 容器模式）。普通业务问题不用加载。
---

# 运行时与云电脑排查

先读命令自己的错误输出。不要打印代理 URL、凭据或密钥。

- **先区分运行模式**：`pulla-doctor` 与 `pulla-netcheck` **仅预装在 Docker 容器模式（Linux 云电脑容器）中**。**本地模式（Windows / macOS / Linux 本地运行）没有这两个命令，切勿在本地模式里调用 `pulla-netcheck` 或 `pulla-doctor`**。
  - Docker 容器模式可用：
    - `pulla-doctor`：容器内能力自检，不访问网络、不读凭据，报告已安装的命令、Python 库、浏览器和虚拟桌面状态。
    - `pulla-netcheck`：检查模型网关、PyPI/npm 镜像源、GitHub 和常见站点的连通性与延迟。失败后换可达镜像（`--index-url`、`--registry`），不要对同一失败源死等。
  - 本地模式（含 Windows 本地）：直接阅读工具/命令自身报错信息排查；需要验证网页可达性时优先使用内置网页读取工具（`WebFetch`）或直接观察内置浏览器报错，不要执行不存在的 `pulla-netcheck`。
- Docker 云电脑容器已预装 Node/npm、`uv`、`curl`、`wget`、`git`、`jq`、`rg`、`sqlite3`、`zip`/`unzip`、`tree`、`poppler-utils`（`pdftotext`/`pdfinfo`/`pdftoppm`），以及常见办公与数据 Python 库（`httpx`、`requests`、`curl_cffi`、`beautifulsoup4`、`lxml`、`pandas`、`openpyxl`、`pypdf`、`python-docx`、`Pillow`）。
- 网页访问统一使用内置 `Browser` / `BrowserExecute` 工具，不要在命令行里另起第二个浏览器。
- 工作目录文件和账号浏览器登录态会持久化；`/tmp`、运行中进程和页内未保存表单在容器重启后不会保留，恢复后请先重新核对页面与文件。

服务端健康检查使用 `/healthz` 和 `/readyz`。部署可以选用 PostgreSQL 或 SQLite，业务资料通过已授权的成果流和文件工具读取。数据库、宿主密钥及 Docker 套接字均属于运维边界。
