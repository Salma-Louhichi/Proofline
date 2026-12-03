"""Score a generated test suite against every seeded bug.

The suite is generated once (LLM cost paid once) and then replayed against a
fresh container of the clean app and one container per seeded bug. A bug is
*detected* when at least one test that passes on the clean app fails on the
bug's variant. Tests that already fail on the clean app are false alarms: they
count against the suite and never count as detections.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from pathlib import Path

from pydantic import BaseModel, Field

from proofline.bench.bugs import BugCatalog, SeededBug, apply_patch
from proofline.guardrails.targets import Target
from proofline.runner.models import Outcome, SandboxResult
from proofline.runner.sandbox import SandboxRequest, run_in_sandbox

HEALTH_TIMEOUT_S = 60


class VariantResult(BaseModel):
    variant: str
    bug: SeededBug | None = None
    passed: int = 0
    failed: list[str] = Field(default_factory=list)
    detecting: list[str] = Field(default_factory=list)
    error: str | None = None

    @property
    def detected(self) -> bool:
        return bool(self.detecting)


class BenchScore(BaseModel):
    suite: str
    tests: int
    clean: VariantResult
    bugs: list[VariantResult]

    @property
    def detected(self) -> int:
        return sum(1 for b in self.bugs if b.detected)

    @property
    def false_alarms(self) -> int:
        return len(self.clean.failed)

    @property
    def validity(self) -> float:
        return self.clean.passed / self.tests if self.tests else 0.0

    def markdown(self) -> str:
        lines = [
            f"## Seeded-bug benchmark ({len(self.bugs)} bugs)",
            "",
            f"- Detected: **{self.detected} of {len(self.bugs)}**",
            f"- Tests failing on the clean app (false alarms before triage): {self.false_alarms}",
            f"- Test validity (pass on clean app): {self.clean.passed}/{self.tests}"
            f" = {self.validity:.0%}",
            "",
            "| Bug | Type | Story | Detected | Tests that caught it |",
            "| --- | --- | --- | --- | --- |",
        ]
        for result in self.bugs:
            bug = result.bug
            assert bug is not None
            caught = ", ".join(f"`{t.split('::')[-1]}`" for t in result.detecting[:3])
            if len(result.detecting) > 3:
                caught += f" +{len(result.detecting) - 3}"
            status = "⚠️ error" if result.error else ("✅" if result.detected else "❌")
            lines.append(
                f"| {bug.id} {bug.title} | {bug.type} | {bug.story} | {status} | {caught} |"
            )
        if self.clean.failed:
            lines += ["", "Failing on the clean app:", ""]
            lines += [f"- `{t}`" for t in self.clean.failed]
        return "\n".join(lines) + "\n"


async def _docker(*args: str, check: bool = True) -> str:
    proc = await asyncio.create_subprocess_exec(
        "docker", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    out, _ = await proc.communicate()
    text = out.decode(errors="replace")
    if check and proc.returncode != 0:
        raise RuntimeError(f"docker {args[0]} failed: {text[-2000:]}")
    return text


async def _wait_healthy(name: str) -> None:
    for _ in range(HEALTH_TIMEOUT_S * 2):
        status = (await _docker("inspect", "-f", "{{.State.Health.Status}}", name)).strip()
        if status == "healthy":
            return
        if status == "unhealthy":
            raise RuntimeError(f"{name} is unhealthy")
        await asyncio.sleep(0.5)
    raise RuntimeError(f"{name} did not become healthy in {HEALTH_TIMEOUT_S}s")


async def run_variant(
    *,
    variant: str,
    app_dir: Path,
    patch: Path | None,
    suite: Path,
    artifacts: Path,
    network: str,
    image: str,
) -> SandboxResult:
    """Build the app (optionally patched), start it on the sandbox network, run the suite."""
    slug = variant.lower()
    tag, name, alias = f"shoplite-bench:{slug}", f"proofline-bench-{slug}", f"shoplite-{slug}"
    with tempfile.TemporaryDirectory(prefix=f"proofline-{slug}-") as tmp:
        copy = Path(tmp) / "app"
        shutil.copytree(app_dir, copy, ignore=shutil.ignore_patterns("__pycache__"))
        if patch is not None:
            applied = apply_patch(patch, copy)
            if applied.returncode != 0:
                raise RuntimeError(f"patch does not apply: {applied.stderr}")
        await _docker("build", "-q", "-t", tag, str(copy))
    await _docker("rm", "-f", name, check=False)
    await _docker(
        "run", "-d", "--name", name, "--network", network, "--network-alias", alias,
        "--env", "SHOPLITE_TEST_MODE=1", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", tag,
    )  # fmt: skip
    try:
        await _wait_healthy(name)
        target = Target.model_validate(
            # Plain HTTP on purpose: the container is only on the internal sandbox network.
            {"name": alias, "owner": "benchmark", "base_url": f"http://{alias}:8000",  # NOSONAR
             "test_env": True}
        )  # fmt: skip
        request = SandboxRequest(
            tests_dir=suite, artifacts_dir=artifacts / slug, target=target,
            image=image, network=network, run_id=f"bench-{slug}",
        )  # fmt: skip
        return await run_in_sandbox(request)
    finally:
        await _docker("rm", "-f", name, check=False)


def _failing(result: SandboxResult) -> list[str]:
    return sorted(c.node_id for c in result.cases if c.outcome in (Outcome.FAILED, Outcome.ERROR))


async def score_suite(
    *,
    suite: Path,
    bench_dir: Path,
    artifacts: Path,
    network: str = "proofline-sandbox",
    image: str = "proofline-runner:dev",
    parallel: int = 3,
    only: list[str] | None = None,
) -> BenchScore:
    catalog = BugCatalog.load(bench_dir / "bugs.yaml")
    app_dir = bench_dir / catalog.app
    common = {"app_dir": app_dir, "suite": suite, "artifacts": artifacts, "network": network,
              "image": image}  # fmt: skip

    clean_run = await run_variant(variant="clean", patch=None, **common)  # type: ignore[arg-type]
    clean_failed = _failing(clean_run)
    clean = VariantResult(
        variant="clean", passed=clean_run.summary.passed, failed=clean_failed,
        error=None if clean_run.cases else f"no results: {clean_run.log_tail[-500:]}",
    )  # fmt: skip

    semaphore = asyncio.Semaphore(parallel)

    async def one(bug: SeededBug) -> VariantResult:
        async with semaphore:
            try:
                run = await run_variant(
                    variant=bug.id,
                    patch=bench_dir / "bugs" / bug.patch_name,
                    **common,  # type: ignore[arg-type]
                )
            except RuntimeError as exc:
                return VariantResult(variant=bug.id, bug=bug, error=str(exc))
        failed = _failing(run)
        return VariantResult(
            variant=bug.id, bug=bug, passed=run.summary.passed, failed=failed,
            detecting=[t for t in failed if t not in clean_failed],
        )  # fmt: skip

    bugs = [b for b in catalog.bugs if not only or b.id in only]
    results = await asyncio.gather(*(one(b) for b in bugs))
    return BenchScore(suite=str(suite), tests=clean_run.summary.total, clean=clean, bugs=results)


async def serve_variant(
    *,
    bugs: list[str],
    bench_dir: Path,
    alias: str,
    network: str = "proofline-sandbox",
    patches: list[Path] | None = None,
) -> str:
    """Start ShopLite with the given seeded bugs applied, reachable as ``alias`` on the
    sandbox network (e.g. the ``shoplite-demo`` target). Returns the container name."""
    catalog = BugCatalog.load(bench_dir / "bugs.yaml")
    name, tag = f"proofline-{alias}", f"shoplite-bench:{alias}"
    with tempfile.TemporaryDirectory(prefix=f"proofline-{alias}-") as tmp:
        copy = Path(tmp) / "app"
        shutil.copytree(bench_dir / catalog.app, copy, ignore=shutil.ignore_patterns("__pycache__"))
        for bug_id in bugs:
            applied = apply_patch(bench_dir / "bugs" / catalog.get(bug_id).patch_name, copy)
            if applied.returncode != 0:
                raise RuntimeError(
                    f"{bug_id} does not apply on top of the others: {applied.stderr}"
                )
        for patch in patches or []:
            applied = apply_patch(patch, copy)
            if applied.returncode != 0:
                raise RuntimeError(f"{patch.name} does not apply: {applied.stderr}")
        await _docker("build", "-q", "-t", tag, str(copy))
    await _docker("rm", "-f", name, check=False)
    await _docker(
        "run",
        "-d",
        "--name",
        name,
        "--network",
        network,
        "--network-alias",
        alias,
        "--env",
        "SHOPLITE_TEST_MODE=1",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--label",
        f"proofline.bugs={','.join(bugs)}",
        tag,
    )
    await _wait_healthy(name)
    return name
