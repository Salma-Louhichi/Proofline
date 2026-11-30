"""Test Author: test cases -> pytest API test modules, checked in the sandbox.

The author may *collect* its tests (syntax, imports, fixtures) but never sees
whether they pass. That is deliberate: a model that can run its tests against a
buggy app tends to "fix" the assertions until they pass, hiding the bug.
Pass/fail is judged later, by execution and triage (ADR-004).
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from proofline.agents.base import AgentResult, Tool, load_prompt, quote, run_agent
from proofline.guardrails.paths import write_in_scope
from proofline.llm.types import ToolSpec
from proofline.runner.models import SandboxResult

if TYPE_CHECKING:
    from proofline.agents.planner import TestCase
    from proofline.llm.budget import Budget
    from proofline.llm.client import LLMClient

PROMPT_VERSION = "author.v1"
CollectFn = Callable[[Path], Awaitable[SandboxResult]]


class AuthoredFile(BaseModel):
    path: str
    case_ids: list[str]


class AuthoredTests(BaseModel):
    files: list[AuthoredFile] = Field(min_length=1)
    notes: str = ""


WRITE_TEST = ToolSpec(
    name="write_test",
    description="Create or replace a pytest module in the generated tests folder.",
    parameters={
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "e.g. test_us08_cart_totals.py"},
            "content": {"type": "string", "description": "Full Python source of the module."},
        },
        "required": ["path", "content"],
        "additionalProperties": False,
    },
)
CHECK_TESTS = ToolSpec(
    name="check_tests",
    description="Collect all generated tests in the sandbox and report errors. Does not run them.",
    parameters={"type": "object", "properties": {}, "additionalProperties": False},
)


def describe_collection(result: SandboxResult) -> str:
    if result.timed_out:
        return "error: collection timed out"
    if result.exit_code == 0:
        return "ok: all modules collected without errors"
    return f"collection failed (exit code {result.exit_code}):\n{result.log_tail[-6000:]}"


def build_tools(root: Path, collect: CollectFn, written: set[str]) -> list[Tool]:
    async def write_test(args: dict[str, Any]) -> str:
        path, content = str(args["path"]), str(args["content"])
        if not Path(path).name.startswith("test_"):
            return "error: test module names must start with test_"
        write_in_scope(root, path, content)
        written.add(path)
        return f"ok: wrote {path} ({len(content)} characters)"

    async def check_tests(_: dict[str, Any]) -> str:
        return describe_collection(await collect(root))

    return [Tool(WRITE_TEST, write_test), Tool(CHECK_TESTS, check_tests)]


async def author_tests(
    *,
    client: LLMClient,
    budget: Budget,
    cases: list[TestCase],
    story_text: str,
    openapi_text: str,
    test_data: str,
    root: Path,
    collect: CollectFn,
) -> AgentResult[AuthoredTests]:
    written: set[str] = set()
    user = "\n\n".join(
        [
            quote("test data", test_data),
            quote("user story", story_text),
            quote("openapi", openapi_text),
            quote("test cases", json.dumps([c.model_dump() for c in cases], indent=1)),
            "Write the tests for these cases now.",
        ]
    )
    result = await run_agent(
        name="author",
        client=client,
        budget=budget,
        system=load_prompt(PROMPT_VERSION),
        user=user,
        output_model=AuthoredTests,
        tools=build_tools(root, collect, written),
    )
    # Trust the files on disk, not the model's claim about them.
    result.output.files = [f for f in result.output.files if f.path in written]
    return result
