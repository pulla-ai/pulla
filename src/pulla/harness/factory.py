"""Runtime factory: local SDK runtime (default) or per-account Docker runtime."""
from pulla.harness.runtime import ModelCredential


def sdk_available() -> bool:
    try:
        from pulla.sdkhost import available
        return bool(available())
    except ImportError:
        return False


def sdk_cli_available() -> bool:
    """Return True only when the platform wheel bundled the Claude Code CLI binary."""
    if not sdk_available():
        return False
    try:
        from pulla.sdkhost import bundled_cli
        return bool(bundled_cli())
    except Exception:
        return False


def build_runtime(*, model=None, credential: ModelCredential | None = None, prefer_sdk: bool = True, environ=None):
    if model is not None or not prefer_sdk:
        raise RuntimeError("生产服务只支持 Claude Agent SDK 运行时；离线模型仅用于测试。")
    if not sdk_available():
        raise RuntimeError("缺少 Claude Agent SDK，请运行 uv sync --extra server --extra harness。")
    from pulla.container.docker import runtime_mode

    mode = runtime_mode(environ)
    cred = credential or ModelCredential()
    if mode == "local":
        from pulla.sdkhost.runtime import SdkRuntime

        return SdkRuntime(credential=cred)
    from pulla.sdkhost.docker_runtime import DockerRuntime

    return DockerRuntime(credential=cred)
