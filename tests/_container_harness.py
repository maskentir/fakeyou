import shutil
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

import pytest

POSTGRES_IMAGE = (
    "postgres:17.11-alpine@sha256:b0f9560a2de083e2cc7382e75f808c7381a32852a7ec49117deedb300e552b24"
)
NEO4J_IMAGE = (
    "neo4j:5.26.34-community@sha256:"
    "2c48628bc28c68d7e2787f76262dfc9d7c21a8f7f290e30da901c489aa7fe50d"
)
REDIS_IMAGE = (
    "redis:8.12-alpine@sha256:5af80107c1eeecb484a2269b80a26d12bfa6521787da4663bd9f19f60a163483"
)
RUSTFS_IMAGE = (
    "rustfs/rustfs:1.0.0-alpha.81@sha256:"
    "4ee605dfe7c6548d1fa1856357e8a1eccd929e3176acf933fafeba3ce09a69f9"
)


@dataclass(frozen=True, slots=True)
class ServiceEndpoint:
    host: str
    port: int


def _run_docker(args: list[str], *, description: str) -> str:
    result = subprocess.run(["docker", *args], capture_output=True, text=True, check=False)
    if result.returncode != 0:
        pytest.fail(f"{description} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def require_docker() -> None:
    if shutil.which("docker") is None:
        pytest.fail("docker binary is required for the real-service harness")
    _run_docker(["info", "--format", "{{.ServerVersion}}"], description="docker daemon probe")


def start_service(image: str, *, name: str, env: Mapping[str, str], container_port: int) -> str:
    args = [
        "run",
        "-d",
        "--rm",
        "--name",
        name,
        "--label",
        "fakeyou-harness=1",
        "-p",
        f"127.0.0.1::{container_port}",
    ]
    for key, value in sorted(env.items()):
        args.extend(["-e", f"{key}={value}"])
    args.append(image)
    return _run_docker(args, description=f"start {name}")


def service_endpoint(container: str, container_port: int) -> ServiceEndpoint:
    output = _run_docker(
        ["port", container, f"{container_port}/tcp"], description=f"port for {container}"
    )
    host, _, port = output.splitlines()[-1].rpartition(":")
    return ServiceEndpoint(host=host, port=int(port))


def wait_ready(
    check: Callable[[], bool], *, description: str, timeout_seconds: float = 120.0
) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.5)
    pytest.fail(f"{description} did not become ready within {timeout_seconds} seconds")


def stop_service(container: str) -> None:
    subprocess.run(["docker", "rm", "-f", container], capture_output=True, check=False)
