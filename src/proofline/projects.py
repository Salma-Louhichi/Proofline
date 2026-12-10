"""Projects: an organization's applications, and the runs started against them.

A project holds what a registered target holds in ``targets.yaml`` (base URL,
whether writes are allowed, user stories, OpenAPI document), but it is created
in the app by the organization. Its domain must be verified (domains.py)
before any run starts, and a run freezes the project as it was at that moment.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, Field, ValidationError, model_validator

from proofline import usage
from proofline.domains import host_of
from proofline.guardrails import PolicyViolation
from proofline.guardrails.targets import Target, TrackerConfig
from proofline.orchestrator.runconfig import RunOptions, build_run_config
from proofline.sealing import seal, unseal
from proofline.specs import StorySet, openapi_operations
from proofline.storage.models import utcnow

if TYPE_CHECKING:
    from proofline.config import Settings
    from proofline.guardrails.targets import TargetRegistry
    from proofline.storage.accounts import Accounts
    from proofline.storage.models import Organization, Project, Run
    from proofline.storage.repo import Repository

MAX_INPUT_BYTES = 1_000_000
# The sample app every organization may try: ShopLite, run by this deployment next to
# the API. It counts as verified because the operator, not the customer, chose it.
SAMPLE_TARGET = "shoplite"
SAMPLE_SLUG = "shoplite-sample"
SAMPLE = "sample"  # Project.verified_by for it


class ProjectError(ValueError):
    """The project's details or files are not usable (the message says why)."""


def check_base_url(value: str) -> str:
    url = value.strip().rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ProjectError("The base URL must start with https:// (or http://) and name a host.")
    if parts.username or parts.password:
        raise ProjectError("The base URL must not contain a user name or password.")
    if parts.query or parts.fragment:
        raise ProjectError("The base URL must not have a query string or fragment.")
    return url


def check_stories(text: str) -> StorySet:
    if len(text.encode()) > MAX_INPUT_BYTES:
        raise ProjectError("The user stories file is larger than 1 MB.")
    try:
        stories = StorySet.model_validate(yaml.safe_load(text))
    except yaml.YAMLError as exc:
        raise ProjectError(f"The user stories are not valid YAML: {exc}") from exc
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"]) or "the file"
        raise ProjectError(f"The user stories do not match the format ({where}: "
                           f"{first['msg']}).") from exc  # fmt: skip
    if not stories.stories:
        raise ProjectError("The user stories file has no stories.")
    return stories


def check_openapi(text: str) -> dict[str, Any]:
    if len(text.encode()) > MAX_INPUT_BYTES:
        raise ProjectError("The OpenAPI document is larger than 1 MB.")
    try:
        spec = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ProjectError(f"The OpenAPI document is not valid JSON: {exc.msg}.") from exc
    if not isinstance(spec, dict) or not isinstance(spec.get("paths"), dict):
        raise ProjectError("The OpenAPI document has no 'paths' object.")
    try:
        operations = openapi_operations(spec)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ProjectError(f"The OpenAPI document could not be read ({exc}).") from exc
    if not operations:
        raise ProjectError("The OpenAPI document describes no operations.")
    return spec


def target_of(project: Project, org: Organization) -> Target:
    return Target(
        name=project.slug,
        owner=org.name,
        base_url=project.base_url,
        test_env=project.test_env,
        description=project.name,
        tracker=TrackerConfig.model_validate(project.tracker or {"kind": "local"}),
    )


def sample_target(registry: TargetRegistry) -> Target | None:
    """The deployment's sample app, if it has one with its stories and OpenAPI document."""
    target = next((t for t in registry.targets if t.name == SAMPLE_TARGET), None)
    if target is None or target.stories is None or target.openapi is None:
        return None
    if not (target.stories.is_file() and target.openapi.is_file()):
        return None
    return target


async def add_sample(
    accounts: Accounts, registry: TargetRegistry, org_id: str, user_id: str
) -> Project:
    """The organization's sample project, created and verified on first use."""
    target = sample_target(registry)
    if target is None or target.stories is None or target.openapi is None:
        raise ProjectError("This deployment has no sample application.")
    existing = await accounts.get_project(org_id, SAMPLE_SLUG)
    if existing is not None:
        return await sync_sample(accounts, registry, existing)
    project = await accounts.create_project(
        org_id,
        user_id,
        slug=SAMPLE_SLUG,
        name="ShopLite (sample)",
        base_url=target.url,
        test_env=True,
        stories=target.stories.read_text(encoding="utf-8"),
        openapi=target.openapi.read_text(encoding="utf-8"),
    )
    await accounts.update_project(
        org_id, project.id, verified_at=utcnow(), verified_host=target.host, verified_by=SAMPLE
    )
    found = await accounts.get_project(org_id, SAMPLE_SLUG)
    assert found is not None
    return found


def is_sample(project: Project) -> bool:
    return project.verified_by == SAMPLE


async def sync_sample(accounts: Accounts, registry: TargetRegistry, project: Project) -> Project:
    """A sample project follows the deployment's sample: if its address moved (a fix,
    a new environment), the project moves with it and stays verified. A sample
    the organization pointed at another host is no longer a sample (edit clears it)."""
    target = sample_target(registry)
    if not is_sample(project) or target is None or project.base_url == target.url:
        return project
    await accounts.update_project(
        project.org_id, project.id, base_url=target.url, verified_host=target.host
    )
    found = await accounts.get_project(project.org_id, project.slug)
    return found or project


def is_verified(project: Project) -> bool:
    return project.verified_at is not None and project.verified_host == host_of(project.base_url)


async def start_run(
    repo: Repository,
    settings: Settings,
    project: Project,
    org: Organization,
    options: RunOptions,
) -> Run:
    """Queue a run of a verified project, with the project frozen into it."""
    if not is_verified(project):
        raise PolicyViolation(
            f"the domain of project '{project.slug}' is not verified; "
            "verify it in Settings → Projects first"
        )
    # The month's runs and budget, and the operator's ceiling for everyone (QA 10).
    remaining = await usage.check(repo, org, ceiling=settings.platform_monthly_usd)
    target = target_of(project, org)
    config = build_run_config(
        target, settings, options, inputs={"stories": project.stories, "openapi": project.openapi}
    )
    if remaining is not None:
        config["max_usd"] = round(min(config["max_usd"], remaining), 2)
    if project.access_mode:
        config["access"] = project.access_mode  # the mode only; the secret stays sealed
    if is_sample(project):
        # The operator's own app on the sandbox network: reached like a registered target.
        config["sample"] = True
    return await repo.create_run(target.name, config, org_id=org.id, project_id=project.id)


# -- how tests sign in (QA 8) -------------------------------------------------------


class TestAccess(BaseModel):
    """Given once per project, so tests never guess how to sign in.

    ``header``: every request of ``auth_api`` carries this header (an API key or a
    long-lived token). ``login``: the sandbox sends ``login_body`` to ``login_path``
    once per batch and puts the token found at ``token_field`` in the header."""

    __test__ = False  # not a pytest class, despite the name

    mode: Literal["header", "login"]
    header_name: str = Field(default="Authorization", pattern=r"^[A-Za-z0-9-]{1,64}$")
    header_value: str = Field(default="", max_length=4000)
    login_path: str = Field(default="", max_length=300)
    login_body: str = Field(default="", max_length=4000)
    token_field: str = Field(default="access_token", pattern=r"^[\w.]{1,100}$")
    scheme: str = Field(default="Bearer", max_length=20)

    @model_validator(mode="after")
    def _complete(self) -> TestAccess:
        if self.mode == "header" and not self.header_value.strip():
            raise ValueError("give the header's value")
        if self.mode == "login":
            if not self.login_path.startswith("/"):
                raise ValueError("the login path starts with /, for example /api/auth/login")
            try:
                if not isinstance(json.loads(self.login_body), dict):
                    raise ValueError
            except ValueError as exc:
                raise ValueError('the login body is a JSON object, e.g. {"email": "..."}') from exc
        return self


async def set_access(
    accounts: Accounts, settings: Settings, project: Project, access: TestAccess | None
) -> None:
    if access is None:
        await accounts.update_project(
            project.org_id, project.id, access_sealed=None, access_mode=None
        )
        return
    sealed = seal(settings, access.model_dump_json(), org_id=project.org_id)
    await accounts.update_project(
        project.org_id, project.id, access_sealed=sealed, access_mode=access.mode
    )


def open_access(settings: Settings, project: Project) -> TestAccess | None:
    if not project.access_sealed:
        return None
    text = unseal(settings, project.access_sealed, org_id=project.org_id)
    return TestAccess.model_validate_json(text)


async def set_tracker(
    accounts: Accounts,
    settings: Settings,
    project: Project,
    config: TrackerConfig,
    token: str | None,
) -> None:
    """Where approved bugs go. An empty token keeps the stored one for the same kind."""
    fields: dict[str, Any] = {"tracker": config.model_dump(exclude_none=True)}
    if config.kind == "local":
        fields["tracker_sealed"] = None
    elif token:
        fields["tracker_sealed"] = seal(settings, token, org_id=project.org_id)
    elif not project.tracker_sealed or (project.tracker or {}).get("kind") != config.kind:
        raise ProjectError(f"Give the {config.kind} token.")
    await accounts.update_project(project.org_id, project.id, **fields)
