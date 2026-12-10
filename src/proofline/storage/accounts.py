"""Organizations, people, sign-in sessions, API keys and projects.

Secrets (session ids, API keys) are random, shown once, and stored only as
SHA-256 hashes. Lookups that happen before the caller's organization is known
(a cookie, an API key, pending invitations) run in system scope; everything else
runs in the caller's scope, so the tenancy filters apply.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from datetime import timedelta
from typing import TYPE_CHECKING, Literal

from sqlalchemy import delete, func, select, update

from proofline import tenancy
from proofline.storage.models import (
    ApiKey,
    Invitation,
    Membership,
    Organization,
    Project,
    User,
    WebSession,
    utcnow,
)

if TYPE_CHECKING:
    from proofline.storage.repo import Repository

Role = Literal["owner", "admin", "reviewer", "viewer"]
ROLES: tuple[Role, ...] = ("owner", "admin", "reviewer", "viewer")
# What an owner may give someone from inside the app. The owner role is fixed to
# whoever created the organization; only the operator changes it (`proofline orgs`).
ASSIGNABLE: tuple[Role, ...] = ("reviewer", "viewer")
MAX_FREE_ORGS = 3  # per person: each one comes with a free model budget
SESSION_TTL = timedelta(hours=12)
API_KEY_PREFIX = "pl_"
_SLUG = re.compile(r"[^a-z0-9]+")


class AccountError(ValueError):
    """A request about accounts that cannot be honoured (shown to the user)."""


def can_manage(role: str | None) -> bool:
    """Members, projects, API keys."""
    return role in ("owner", "admin")


def can_review(role: str | None) -> bool:
    """Approve or reject plans, bug reports and test pull requests; start runs."""
    return role in ("owner", "admin", "reviewer")


def slugify(text: str, *, max_length: int = 40) -> str:
    slug = _SLUG.sub("-", text.lower()).strip("-")[:max_length].strip("-")
    return slug or "org"


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(10)}"


class Accounts:
    def __init__(self, repo: Repository) -> None:
        self.repo = repo

    # -- organizations ---------------------------------------------------------

    async def create_org(self, name: str, owner_id: str) -> Organization:
        name = name.strip()
        if not 2 <= len(name) <= 80:
            raise AccountError("An organization name has 2 to 80 characters.")
        async with self.repo.session() as s:
            free = await s.scalar(
                select(func.count())
                .select_from(Membership)
                .join(Organization, Organization.id == Membership.org_id)
                .where(
                    Membership.user_id == owner_id,
                    Membership.role == "owner",
                    Organization.plan == "free",
                )
            )
            if (free or 0) >= MAX_FREE_ORGS:
                raise AccountError(
                    f"You already own {MAX_FREE_ORGS} organizations on the Free plan. "
                    "Upgrade or delete one first."
                )
            base = slugify(name)
            slug, n = base, 1
            while await s.scalar(select(Organization.id).where(Organization.slug == slug)):
                n += 1
                slug = f"{base[:36]}-{n}"
            org = Organization(id=_id("org"), slug=slug, name=name)
            s.add(org)
            await s.flush()
            s.add(Membership(org_id=org.id, user_id=owner_id, role="owner"))
        return org

    async def set_usd_cap(self, org_id: str, cap: float | None) -> None:
        async with self.repo.session() as s:
            await s.execute(
                update(Organization).where(Organization.id == org_id).values(usd_cap=cap)
            )

    async def set_plan(self, org_id: str, **fields: object) -> None:
        """Plan and Stripe fields, from the billing webhook."""
        async with self.repo.session() as s:
            await s.execute(update(Organization).where(Organization.id == org_id).values(**fields))

    async def set_retention(self, org_id: str, days: int | None) -> None:
        async with self.repo.session() as s:
            await s.execute(
                update(Organization).where(Organization.id == org_id).values(retention_days=days)
            )

    async def set_notify(self, org_id: str, kind: str | None, sealed: str | None) -> None:
        async with self.repo.session() as s:
            await s.execute(
                update(Organization)
                .where(Organization.id == org_id)
                .values(notify_kind=kind, notify_sealed=sealed)
            )

    async def get_org(self, org_id: str) -> Organization | None:
        async with self.repo.session() as s:
            return await s.get(Organization, org_id)

    async def orgs_of(self, user_id: str) -> list[tuple[Organization, str]]:
        async with self.repo.session() as s:
            rows = await s.execute(
                select(Organization, Membership.role)
                .join(Membership, Membership.org_id == Organization.id)
                .where(Membership.user_id == user_id)
                .order_by(Organization.name)
            )
            return [(org, role) for org, role in rows]

    async def role(self, org_id: str, user_id: str) -> str | None:
        async with self.repo.session() as s:
            membership = await s.get(Membership, (org_id, user_id))
            return membership.role if membership else None

    async def members(self, org_id: str) -> list[tuple[User, str]]:
        async with self.repo.session() as s:
            rows = await s.execute(
                select(User, Membership.role)
                .join(Membership, Membership.user_id == User.id)
                .where(Membership.org_id == org_id)
                .order_by(User.email)
            )
            return [(user, role) for user, role in rows]

    async def set_role(
        self, org_id: str, user_id: str, role: Role | None, *, operator: bool = False
    ) -> None:
        """Change a member's role, or remove them (role None).

        From the app, only reviewer and viewer are given, and an owner is neither
        changed nor removed. The operator (``operator=True``, the CLI) may do both,
        and an organization still always keeps at least one owner."""
        async with self.repo.session() as s:
            membership = await s.get(Membership, (org_id, user_id), with_for_update=True)
            if membership is None:
                raise AccountError("No such member.")
            if not operator:
                if membership.role == "owner":
                    raise AccountError(
                        "The owner stays the owner. Only the Proofline operator can change that."
                    )
                if role is not None and role not in ASSIGNABLE:
                    raise AccountError("Members can be reviewers or viewers.")
            if membership.role == "owner" and role != "owner":
                owners = await s.scalar(
                    select(func.count())
                    .select_from(Membership)
                    .where(Membership.org_id == org_id, Membership.role == "owner")
                )
                if (owners or 0) <= 1:
                    raise AccountError("An organization needs at least one owner.")
            if role is None:
                await s.execute(
                    delete(Membership).where(
                        Membership.org_id == org_id, Membership.user_id == user_id
                    )
                )
            else:
                membership.role = role

    # -- people ------------------------------------------------------------------

    async def upsert_user(self, *, issuer: str, subject: str, email: str, name: str) -> User:
        """The identity provider is the source of truth for email and name."""
        async with self.repo.session() as s:
            user = await s.scalar(
                select(User).where(User.issuer == issuer, User.subject == subject)
            )
            if user is None:
                user = User(id=_id("usr"), issuer=issuer, subject=subject, email="", name="")
                s.add(user)
            user.email = email.strip().lower()
            user.name = (name.strip() or email)[:120]
            user.last_login_at = utcnow()
        return user

    async def get_user(self, user_id: str) -> User | None:
        async with self.repo.session() as s:
            return await s.get(User, user_id)

    async def invite(self, org_id: str, email: str, role: Role, invited_by: str) -> Invitation:
        email = email.strip().lower()
        if "@" not in email or len(email) > 254:
            raise AccountError("Enter a valid email address.")
        if role not in ASSIGNABLE:
            raise AccountError("Invite people as reviewers or viewers.")
        async with self.repo.session() as s:
            member = await s.scalar(
                select(Membership.user_id)
                .join(User, User.id == Membership.user_id)
                .where(Membership.org_id == org_id, User.email == email)
            )
            if member:
                raise AccountError(f"{email} is already a member.")
            existing = await s.scalar(
                select(Invitation).where(Invitation.org_id == org_id, Invitation.email == email)
            )
            if existing is not None:
                existing.role = role
                return existing
            invitation = Invitation(org_id=org_id, email=email, role=role, invited_by=invited_by)
            s.add(invitation)
        return invitation

    async def invitations(self, org_id: str) -> list[Invitation]:
        async with self.repo.session() as s:
            rows = await s.scalars(
                select(Invitation).where(Invitation.org_id == org_id).order_by(Invitation.email)
            )
            return list(rows)

    async def revoke_invitation(self, org_id: str, invitation_id: int) -> None:
        async with self.repo.session() as s:
            await s.execute(
                delete(Invitation).where(
                    Invitation.org_id == org_id, Invitation.id == invitation_id
                )
            )

    async def accept_invitations(self, user: User) -> list[str]:
        """Turn every pending invitation for the user's email into a membership.

        Only for emails the identity provider vouches for (the caller checks)."""
        with tenancy.system():
            async with self.repo.session() as s:
                pending = list(
                    await s.scalars(select(Invitation).where(Invitation.email == user.email))
                )
                joined = []
                for invitation in pending:
                    if await s.get(Membership, (invitation.org_id, user.id)) is None:
                        s.add(
                            Membership(
                                org_id=invitation.org_id, user_id=user.id, role=invitation.role
                            )
                        )
                        joined.append(invitation.org_id)
                    await s.delete(invitation)
        return joined

    # -- browser sessions --------------------------------------------------------------

    async def create_session(self, user_id: str, org_id: str | None) -> str:
        secret = secrets.token_urlsafe(32)
        async with self.repo.session() as s:
            s.add(
                WebSession(
                    id_sha256=_hash(secret),
                    user_id=user_id,
                    org_id=org_id,
                    expires_at=utcnow() + SESSION_TTL,
                )
            )
        return secret

    async def resolve_session(self, secret: str) -> tuple[User, WebSession] | None:
        if not secret:
            return None
        async with self.repo.session() as s:
            session = await s.get(WebSession, _hash(secret))
            if session is None or session.expires_at <= utcnow():
                return None
            user = await s.get(User, session.user_id)
            return (user, session) if user else None

    async def switch_org(self, secret: str, org_id: str) -> None:
        async with self.repo.session() as s:
            await s.execute(
                update(WebSession)
                .where(WebSession.id_sha256 == _hash(secret))
                .values(org_id=org_id)
            )

    async def end_session(self, secret: str) -> None:
        async with self.repo.session() as s:
            await s.execute(delete(WebSession).where(WebSession.id_sha256 == _hash(secret)))
            await s.execute(delete(WebSession).where(WebSession.expires_at <= utcnow()))

    # -- API keys --------------------------------------------------------------------

    async def create_api_key(self, org_id: str, name: str, created_by: str) -> tuple[ApiKey, str]:
        name = name.strip()
        if not 1 <= len(name) <= 60:
            raise AccountError("A key name has 1 to 60 characters.")
        secret = API_KEY_PREFIX + secrets.token_urlsafe(32)
        key = ApiKey(
            id=_id("key"),
            org_id=org_id,
            name=name,
            prefix=secret[:11],
            secret_sha256=_hash(secret),
            created_by=created_by,
        )
        async with self.repo.session() as s:
            s.add(key)
        return key, secret

    async def api_keys(self, org_id: str) -> list[ApiKey]:
        async with self.repo.session() as s:
            rows = await s.scalars(
                select(ApiKey).where(ApiKey.org_id == org_id).order_by(ApiKey.created_at.desc())
            )
            return list(rows)

    async def revoke_api_key(self, org_id: str, key_id: str) -> None:
        async with self.repo.session() as s:
            await s.execute(
                update(ApiKey)
                .where(ApiKey.org_id == org_id, ApiKey.id == key_id, ApiKey.revoked_at.is_(None))
                .values(revoked_at=utcnow())
            )

    async def resolve_api_key(self, secret: str) -> ApiKey | None:
        if not secret.startswith(API_KEY_PREFIX):
            return None
        with tenancy.system():
            async with self.repo.session() as s:
                key = await s.scalar(select(ApiKey).where(ApiKey.secret_sha256 == _hash(secret)))
                if key is None or key.revoked_at is not None:
                    return None
                key.last_used_at = utcnow()
        return key

    # -- projects ----------------------------------------------------------------------

    async def create_project(
        self, org_id: str, created_by: str | None, **fields: object
    ) -> Project:
        project = Project(
            id=_id("prj"),
            org_id=org_id,
            created_by=created_by,
            verification_token=secrets.token_hex(16),
            **fields,
        )
        async with self.repo.session() as s:
            taken = await s.scalar(
                select(Project.id).where(Project.org_id == org_id, Project.slug == project.slug)
            )
            if taken:
                raise AccountError(f"A project named '{project.slug}' already exists.")
            s.add(project)
        return project

    async def projects(self, org_id: str) -> list[Project]:
        async with self.repo.session() as s:
            rows = await s.scalars(
                select(Project).where(Project.org_id == org_id).order_by(Project.name)
            )
            return list(rows)

    async def get_project(self, org_id: str, slug: str) -> Project | None:
        async with self.repo.session() as s:
            return await s.scalar(
                select(Project).where(Project.org_id == org_id, Project.slug == slug)
            )

    async def update_project(self, org_id: str, project_id: str, **fields: object) -> None:
        async with self.repo.session() as s:
            await s.execute(
                update(Project)
                .where(Project.org_id == org_id, Project.id == project_id)
                .values(**fields)
            )

    async def delete_project(self, org_id: str, project_id: str) -> None:
        async with self.repo.session() as s:
            await s.execute(
                delete(Project).where(Project.org_id == org_id, Project.id == project_id)
            )
