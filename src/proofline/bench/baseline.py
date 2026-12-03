"""Non-LLM baseline: Schemathesis (property-based testing from the OpenAPI spec).

For the clean app and each seeded bug: start the variant, log in as a customer,
run every Schemathesis check with a fixed seed, and compare the failing checks
with the clean app's. A bug counts as found when the variant fails a check the
clean app passes. That is *more lenient* than Proofline's scoring (Schemathesis
has no notion of user stories), which is said wherever the numbers appear.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
from pathlib import Path

from defusedxml import ElementTree
from pydantic import BaseModel, Field

from proofline.bench.bugs import BugCatalog
from proofline.bench.score import _docker, serve_variant

SCHEMATHESIS = (
    "schemathesis/schemathesis@sha256:"
    "1d25affc81d9ba08d6a6720ec645d6b95722b510d6ca69ff4395ef146d3270fe"
)
LOGIN = (
    "import httpx,sys;"
    "r=httpx.post(sys.argv[1]+'/api/auth/login',"
    "json={'email':'alice@shoplite.test','password':'alice-pass-123'},timeout=30);"
    "print(r.json()['access_token'])"
)


class BaselineVariant(BaseModel):
    bug_id: str
    bug_type: str
    detected: bool
    new_failures: list[str] = Field(default_factory=list)


class BaselineResult(BaseModel):
    clean_failures: list[str]
    variants: list[BaselineVariant]
    minutes: float

    @property
    def detected(self) -> int:
        return sum(v.detected for v in self.variants)

    def table_row(self) -> str:
        return (
            f"| Schemathesis baseline (no LLM) | {self.detected} / {len(self.variants)} | "
            f"{len(self.clean_failures)} | n/a | n/a | $0.00 | {self.minutes:.0f} |"
        )

    def markdown(self) -> str:
        lines = [
            "## Schemathesis baseline",
            "",
            self.table_row(),
            "",
            f"- Failing checks on the clean app (false reports): {len(self.clean_failures)}",
            "- Found = the variant fails a check the clean app passes (lenient: no story mapping)",
            "",
            "| Bug | Type | Found | New failing checks |",
            "| --- | --- | --- | --- |",
        ]
        for v in self.variants:
            shown = ", ".join(f"`{f}`" for f in v.new_failures[:3])
            lines.append(
                f"| {v.bug_id} | {v.bug_type} | {'✅' if v.detected else '❌'} | {shown} |"
            )
        return "\n".join(lines) + "\n"


async def run_schemathesis(alias: str, spec: Path, network: str) -> list[str]:
    # Plain HTTP: a container on the internal benchmark network.
    url = f"http://{alias}:8000"  # NOSONAR
    token = (
        (
            await _docker(
                "run",
                "--rm",
                "--network",
                network,
                "--entrypoint",
                "python",
                "proofline-runner:dev",
                "-c",
                LOGIN,
                url,
            )
        )
        .strip()
        .splitlines()[-1]
    )
    with tempfile.TemporaryDirectory(prefix="proofline-st-") as tmp:
        out = Path(tmp)
        out.chmod(0o777)
        await _docker(
            "run",
            "--rm",
            "--network",
            network,
            "--mount",
            f"type=bind,src={spec.resolve()},dst=/spec/openapi.json,readonly",
            "--mount",
            f"type=bind,src={out},dst=/out",
            SCHEMATHESIS,
            "run",
            "/spec/openapi.json",
            "-u",
            url,
            "-H",
            f"Authorization: Bearer {token}",
            "--checks",
            "all",
            "--max-examples",
            "25",
            "--seed",
            "1",
            "--report",
            "junit",
            "--report-junit-path",
            "/out/junit.xml",
            check=False,
        )
        report = out / "junit.xml"
        if not report.is_file():
            return ["schemathesis produced no report"]
        root = ElementTree.fromstring(report.read_text(encoding="utf-8", errors="replace"))
    failing = []
    # One <testcase> per operation, one <failure message="ST…"> per failed check.
    for case in root.iter("testcase"):
        for failure in [*case.findall("failure"), *case.findall("error")]:
            failing.append(f"{case.get('name', '?')} · {failure.get('message', 'error')}")
    return sorted(set(failing))


async def run_baseline(
    *,
    bench_dir: Path,
    network: str = "proofline-sandbox",
    parallel: int = 3,
    only: list[str] | None = None,
) -> BaselineResult:
    started = time.monotonic()
    catalog = BugCatalog.load(bench_dir / "bugs.yaml")
    spec = bench_dir / catalog.app / "openapi.json"

    async def failures_for(alias: str, bugs: list[str]) -> list[str]:
        await serve_variant(bugs=bugs, bench_dir=bench_dir, alias=alias, network=network)
        try:
            return await run_schemathesis(alias, spec, network)
        finally:
            await _docker("rm", "-f", f"proofline-{alias}", check=False)

    clean = set(await failures_for("shoplite-st-clean", []))
    semaphore = asyncio.Semaphore(parallel)

    async def one(bug_id: str) -> BaselineVariant:
        bug = catalog.get(bug_id)
        async with semaphore:
            found = set(await failures_for(f"shoplite-st-{bug.id.lower()}", [bug.id]))
        new = sorted(found - clean)
        return BaselineVariant(
            bug_id=bug.id, bug_type=bug.type, detected=bool(new), new_failures=new
        )

    ids = [b.id for b in catalog.bugs if not only or b.id in only]
    variants = list(await asyncio.gather(*(one(i) for i in ids)))
    return BaselineResult(
        clean_failures=sorted(clean), variants=variants, minutes=(time.monotonic() - started) / 60
    )


def save(result: BaselineResult, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "baseline.json").write_text(json.dumps(result.model_dump(), indent=2))
    (out / "baseline.md").write_text(result.markdown(), encoding="utf-8")
