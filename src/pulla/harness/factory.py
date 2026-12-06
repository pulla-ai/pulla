"""The product has one execution path: the SDK inside an account container."""
from pulla.harness.runtime import ModelCredential


def sdk_available() -> bool:
    try:
        from pulla.sdkhost import available
        return bool(available())
    except ImportError:
        return False


def build_runtime(*, model=None, credential: ModelCredential | None = None, prefer_sdk: bool = True):
    if model is not None or not prefer_sdk:
        raise RuntimeError("生产服务只支持容器内 Claude Agent SDK；离线模型仅用于测试。")
    if not sdk_available():
        raise RuntimeError("缺少 Claude Agent SDK，请运行 uv sync --extra server --extra harness。")
    from pulla.container.docker import runtime_mode
    from pulla.sdkhost.docker_runtime import DockerRuntime
    runtime_mode()
    return DockerRuntime(credential=credential or ModelCredential())
