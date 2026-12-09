from __future__ import annotations

import stat
import sys
import textwrap
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

pytest_plugins = ["pytester"]

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture
async def repo(tmp_path: Path) -> AsyncIterator[Any]:
    """An empty SQLite database with the schema (test files may define their own)."""
    from proofline.storage.repo import Repository, make_engine

    repository = Repository(make_engine(f"sqlite+aiosqlite:///{tmp_path / 'db.sqlite'}"))
    await repository.create_schema()
    yield repository
    await repository.engine.dispose()


@pytest.fixture
def registry() -> Any:
    from proofline.guardrails.targets import TargetRegistry

    return TargetRegistry.load(REPO_ROOT / "targets.yaml")


JUNIT = (
    '<testsuite><testcase classname="test_a" name="test_ok"/>'
    '<testcase classname="test_a" name="test_bad"><failure message="boom"/></testcase></testsuite>'
)

FAKE_DOCKER = textwrap.dedent(
    f"""\
    #!{sys.executable}
    import os, signal, sys, time
    from pathlib import Path
    args = sys.argv[1:]
    state = Path(os.environ["FAKE_DOCKER_STATE"])
    if args[0] == "kill":
        pid = int((state / args[1]).read_text())
        os.kill(pid, signal.SIGTERM)
        sys.exit(0)
    name = args[args.index("--name") + 1]
    (state / name).write_text(str(os.getpid()))
    artifacts = next(m for m in args if "dst=/artifacts" in m).split(",")[1].removeprefix("src=")
    mode = os.environ["FAKE_DOCKER_MODE"]
    print("collected 2 items")
    if mode == "sleep":
        time.sleep(60)
    if mode in ("ok", "violations"):
        Path(artifacts, "junit.xml").write_text({JUNIT!r})
    if mode == "violations":
        log = Path(artifacts, "network-violations.jsonl")
        log.write_text('{{"host": "a"}}\\n{{"host": "b"}}\\n')
    sys.exit(1)
    """
)


@pytest.fixture
def fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    binary = tmp_path / "docker"
    binary.write_text(FAKE_DOCKER)
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setenv("FAKE_DOCKER_STATE", str(state))
    return str(binary)


@pytest.fixture(scope="session")
def spans() -> Any:
    """One in-memory OpenTelemetry exporter for the whole session (providers are global)."""
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    return exporter
