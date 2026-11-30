"""Security guardrails. Every rule here is enforced in code and covered by a test."""


class PolicyViolation(Exception):
    """A guardrail refused an action."""
