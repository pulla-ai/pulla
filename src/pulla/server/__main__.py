"""Run the local Pulla HTTP server.

Example (from the repository root, in a shell where you already set any
needed variables — do not source a .env file from this program):

    PULLA_ADMINS=admin uv run --extra server --extra harness python -m pulla.server --data var/pulla --admin admin

"""

from __future__ import annotations

import argparse
from pathlib import Path

from pulla.server.app import create_app
from pulla.templates.access import load_access


def main(argv=None):
    parser = argparse.ArgumentParser(description="Pulla 本地服务（会话、能力池、定时任务、工单模板管理）")
    parser.add_argument("--data", default="var/pulla", help="数据目录")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument(
        "--admin",
        action="append",
        default=[],
        help="管理员账号，可重复。也可用环境变量 PULLA_ADMINS（逗号分隔）",
    )
    parser.add_argument("--static", default=None, help="可选的前端构建目录")
    args = parser.parse_args(argv)
    from pulla.container.docker import ContainerError, manager_for, runtime_mode

    try:
        runtime_mode()
    except ContainerError as exc:
        raise SystemExit(f"启动失败：{exc}") from exc
    from pulla.harness.factory import sdk_available
    if not sdk_available():
        raise SystemExit("启动失败：缺少 Claude Agent SDK，请运行 uv sync --extra server --extra harness")
    mgr = manager_for(Path(args.data))
    docker_ok, docker_detail = mgr.available(refresh=True)
    if not docker_ok:
        raise SystemExit(
            f"启动失败：Pulla 必须容器化运行，当前 Docker 不可用（{docker_detail}）。"
            "请先启动 Docker Desktop、OrbStack、Colima 或 Linux Docker Engine。"
        )
    if not mgr.image_present():
        raise SystemExit(
            f"启动失败：缺少云电脑容器镜像 {mgr.config.image}，请运行 docker pull {mgr.config.image} 或通过项目构建脚本安装。"
        )
    try:
        mgr.validate_cli()
    except (ContainerError, RuntimeError) as exc:
        raise SystemExit(f"启动失败：{exc}") from exc
    print(
        f"云电脑容器运行时已就绪（context={mgr.config.context or 'default'}，image={mgr.config.image}）"
    )

    access = load_access(admins=args.admin or None)
    if args.admin:
        access = load_access(admins=args.admin)
    from pulla.browser.local import default_browser

    app = create_app(
        Path(args.data),
        access=access,
        model=None,
        manage_runtime=True,
        browser=default_browser(Path(args.data)),
        static_dir=Path(args.static) if args.static else None,
    )
    app.state.harness.settings.isolate_process()
    from pulla.auth import bootstrap_admins

    written = bootstrap_admins(app.state.harness.accounts, access.admins, Path(args.data) / "secrets")
    if written:
        print(f"已为管理员生成初始密码，保存在本机文件：{written}（只有当前用户可读）")
    elif not app.state.harness.accounts.has_accounts():
        print(
            f"首次启动提示：当前尚无账号，打开 http://{args.host}:{args.port} 即可在登录页直接创建首个管理员账号"
            "（或带 --admin admin 启动自动生成初始密码）。"
        )
    try:
        import uvicorn
    except ImportError as exc:
        raise SystemExit("启动服务需要安装可选依赖 pulla[server]") from exc
    from pulla.server.operations import configure_logging
    configure_logging()
    uvicorn.run(app, host=args.host, port=args.port, log_level="info", log_config=None, access_log=False)


if __name__ == "__main__":
    main()
