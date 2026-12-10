"""Evidence for every failure: what the sandbox records, the contract rules that
decide test bugs by code, the replay check, and the report section."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from proofline.runner import sandbox_plugin as sp
from proofline.runner.junit import parse_junit_file, parse_junit_xml
from proofline.runner.models import CaseResult, HttpExchange, Outcome
from proofline.triage import contract, evidence


class Shop(BaseHTTPRequestHandler):
    flips = 0

    def _send(self, status: int, body: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body.encode())

    def do_GET(self) -> None:
        if self.path == "/api/products/1":
            self._send(200, '{"id": 1}')
        elif self.path == "/api/flaky":
            Shop.flips += 1
            self._send(500 if Shop.flips == 1 else 200, '{"ok": true}')
        else:
            self._send(404, '{"detail": "Not Found"}')

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        self._send(422, '{"detail": "bad body"}')

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def shop() -> Iterator[int]:
    Shop.flips = 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), Shop)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()


TESTS = """
def test_guessed_login(api):
    r = api.post("/api/token", json={"username": "alice", "password": "alice-pass-123"})
    assert r.status_code == 200

def test_missing_product(api):
    assert api.get("/api/products/1").status_code == 200
    assert api.get("/api/products/99").status_code == 200

def test_flaky_answer(api):
    assert api.get("/api/flaky").status_code == 200

def test_passes(api):
    assert api.get("/api/products/1").status_code == 200
"""


def test_failed_tests_carry_their_requests_masked_and_replayed(
    pytester: pytest.Pytester, shop: int, tmp_path: Path
) -> None:
    pytester.makepyfile(test_generated=TESTS)
    pytester._monkeypatch.setenv(sp.BASE_URL_ENV, f"http://127.0.0.1:{shop}")
    pytester._monkeypatch.setenv(sp.ALLOWED_HOSTS_ENV, f"127.0.0.1:{shop}")
    junit = tmp_path / "junit.xml"
    result = pytester.runpytest_subprocess(
        "-p", "proofline.runner.sandbox_plugin", f"--junitxml={junit}"
    )
    result.assert_outcomes(passed=1, failed=3)
    cases = {c.name: c for c in parse_junit_file(junit)}

    login = cases["test_guessed_login"].last_exchange
    assert login is not None
    assert (login.method, login.path, login.status) == ("POST", "/api/token", 422)
    assert "alice-pass-123" not in login.request_body  # secrets never leave the sandbox
    assert '"password":"***"' in login.request_body
    assert login.replay_note == "not replayed: it could change data"

    missing = cases["test_missing_product"]
    assert [e.status for e in missing.http] == [200, 404]
    assert missing.http[-1].replay_status == 404  # the application really answers 404

    flaky = cases["test_flaky_answer"].last_exchange
    assert flaky is not None
    assert (flaky.status, flaky.replay_status) == (500, 200)
    assert cases["test_passes"].http == []  # only failures carry evidence


def test_malformed_evidence_from_the_sandbox_is_dropped() -> None:
    xml = (
        '<testsuite><testcase classname="m" name="t"><properties>'
        '<property name="proofline.http" value="[{&quot;method&quot;: 5}]"/>'
        '</properties><failure message="boom"/></testcase></testsuite>'
    )
    assert parse_junit_xml(xml)[0].http == []


OPENAPI = {
    "paths": {
        "/api/auth/login": {
            "post": {
                "requestBody": {
                    "content": {
                        "application/json": {"schema": {"$ref": "#/components/schemas/Login"}}
                    }
                }
            }
        },
        "/api/products/{id}": {"get": {}},
    },
    "components": {
        "schemas": {
            "Login": {
                "type": "object",
                "required": ["email", "password"],
                "properties": {"email": {"type": "string"}, "password": {"type": "string"}},
            }
        }
    },
}


def _case(**exchange: object) -> CaseResult:
    return CaseResult(
        node_id="m::t", name="t", classname="m", outcome=Outcome.FAILED,
        http=[HttpExchange.model_validate({"url": "http://shop/x", **exchange})],
    )  # fmt: skip


@pytest.mark.parametrize(
    ("exchange", "expected"),
    [
        ({"method": "POST", "path": "/api/token", "status": 404}, "not in the API description"),
        ({"method": "DELETE", "path": "/api/products/3", "status": 405}, "only has GET there"),
        (
            {"method": "POST", "path": "/api/auth/login", "status": 422,
             "request_body": '{"username": "alice", "password": "***"}'},
            "missing required field 'email'",
        ),
        (
            {"method": "POST", "path": "/api/auth/login", "status": 422,
             "request_body": '{"email": 5, "password": "***"}'},
            "field 'email' should be string",
        ),
    ],
)  # fmt: skip
def test_the_contract_decides_broken_tests_by_code(
    exchange: dict[str, object], expected: str
) -> None:
    verdict = contract.check(_case(**exchange), OPENAPI, "http://shop")
    assert verdict is not None
    assert verdict.kind == "test_bug"
    assert expected in verdict.summary


@pytest.mark.parametrize(
    "exchange",
    [
        {"method": "GET", "path": "/api/products/99", "status": 404},  # a documented path
        {"method": "POST", "path": "/api/auth/login", "status": 422,
         "request_body": '{"email": "a@b", "password": "***"}'},  # a valid body
        {"method": "GET", "path": "/api/products/1", "status": 500},  # not a contract matter
    ],
)  # fmt: skip
def test_the_contract_leaves_real_failures_alone(exchange: dict[str, object]) -> None:
    assert contract.check(_case(**exchange), OPENAPI, "http://shop") is None


def test_a_base_path_is_stripped_before_matching() -> None:
    case = _case(method="POST", path="/v2/api/nothing", status=404)
    verdict = contract.check(case, OPENAPI, "http://shop/v2")
    assert verdict is not None
    assert "POST /api/nothing" in verdict.summary


def test_the_report_shows_the_real_request_and_the_replay() -> None:
    case = _case(
        method="GET", path="/api/products/9", status=500, response_body='{"err": 1}',
        replay_status=500,
    )  # fmt: skip
    text = evidence.section(case, ["failed", "failed", "failed"])
    assert "Reruns: failed, failed, failed" in text
    assert "**Request**: `GET http://shop/x`" in text
    assert "**Response**: `500`" in text
    assert "Replayed once outside the test: 500 (same answer)" in text
    assert evidence.replay_mismatch(case.last_exchange) is None
    flaky = _case(method="GET", path="/a", status=500, replay_status=200)
    reason = evidence.replay_mismatch(flaky.last_exchange)
    assert reason is not None
    assert "answered 200, not 500" in reason
    assert "No HTTP exchange" in evidence.section(None, [])
    json.dumps(case.model_dump())  # stored with the run's execution


PAGES = """
import pytest

class Response:
    def __init__(self, url, status): self.url, self.status = url, status

class Page:
    def goto(self, url, **kwargs):
        return Response("http://shop" + url, 404 if "products" in url else 200)

@pytest.fixture
def page():
    return Page()

def test_guess(page):
    assert page.goto("/").status == 200
    assert page.goto("/products?q=zz", timeout=5).status == 200
"""


def test_pages_a_browser_test_opens_are_recorded(pytester: pytest.Pytester, tmp_path: Path) -> None:
    pytester.makepyfile(test_ui=PAGES)
    junit = tmp_path / "junit.xml"
    pytester.runpytest_subprocess("-p", "proofline.runner.sandbox_plugin", f"--junitxml={junit}")
    [case] = parse_junit_file(junit)
    assert [(e.kind, e.path, e.status) for e in case.http] == [
        ("page", "/", 200),
        ("page", "/products", 404),
    ]


def test_a_guessed_page_is_a_broken_test_and_a_known_one_is_not() -> None:
    case = _case(method="GET", path="/products", status=404, kind="page")
    guessed = contract.check(case, OPENAPI, "http://shop", "Search from the home page")
    assert guessed is not None
    assert guessed.kind == "test_bug"
    assert "opened the page /products" in guessed.summary
    for known in ("Open /products?q=x to search", "/products — Catalogue: list"):
        assert contract.check(case, OPENAPI, "http://shop", known) is None  # it should exist
    other = contract.check(case, OPENAPI, "http://shop", "see /products/{id} and /products-old")
    assert other is not None
    opened = _case(method="GET", path="/products", status=200, kind="page")
    assert contract.check(opened, OPENAPI, "http://shop", "") is None


def test_a_documented_success_status_is_not_a_bug() -> None:
    spec: dict[str, object] = {"paths": {"/api/test/reset": {"post": {"responses": {"204": {}}}},
                      "/api/orders": {"post": {"responses": {"201": {}, "200": {}}}}}}  # fmt: skip
    reset = _case(method="POST", path="/api/test/reset", status=204)
    reset.message = "AssertionError: reset failed\nassert 204 == 200\n +  where 204 = ..."
    verdict = contract.check(reset, spec, "http://shop")
    assert verdict is not None
    assert "expected 200 from POST /api/test/reset" in verdict.summary
    # The requirement itself asks for 200: documents disagree, a person decides.
    assert contract.check(reset, spec, "http://shop", criterion="answers 200") is None
    order = _case(method="POST", path="/api/orders", status=200)
    order.message = "assert 200 == 201"
    assert contract.check(order, spec, "http://shop") is None  # both documented: may be a bug
    order.message = "assert 200 == 422"  # accepted what it should refuse
    assert contract.check(order, spec, "http://shop") is None


def test_values_over_the_documented_limits_are_the_tests_mistake() -> None:
    schema = {"type": "object", "properties": {
        "quantity": {"type": "integer", "minimum": 1, "maximum": 10},
        "name": {"type": "string", "minLength": 2}, "price": {"type": "number",
        "exclusiveMinimum": 0}, "password": {"type": "string", "minLength": 8}}}  # fmt: skip
    body = {"requestBody": {"content": {"application/json": {"schema": schema}}}}
    spec = {"paths": {"/api/cart/items": {"post": body}}}
    sent = {"method": "POST", "path": "/api/cart/items", "status": 422}
    for wrong, why in [
        ('{"quantity": 12}', "quantity' is 12, the limit is at most 10"),
        ('{"quantity": 0}', "at least 1"),
        ('{"price": 0}', "above 0"),
        ('{"name": "x"}', "shorter than 2"),
    ]:
        verdict = contract.check(_case(**sent, request_body=wrong), spec, "http://shop")
        assert verdict is not None, wrong
        assert why in verdict.summary
    fine = _case(**sent, request_body='{"quantity": 10, "price": 0.5, "password": "***"}')
    assert contract.check(fine, spec, "http://shop") is None  # refused although valid: look


def test_the_analyst_reads_the_same_exchanges_as_the_reviewer() -> None:
    from proofline.agents.triage import FailureContext

    case = _case(method="PATCH", path="/api/cart/items/1", status=404,
                 request_body='{"quantity":1}', replay_status=None,
                 response_body='{"detail":"product is not in the cart"}')  # fmt: skip
    prompt = FailureContext(run_id="r", node_id="t", requests=evidence.transcript(case)).as_prompt()
    assert 'PATCH /api/cart/items/1 body {"quantity":1} -> 404' in prompt
    assert "product is not in the cart" in prompt
    assert evidence.transcript(None) == ""


def test_the_page_is_shown_to_the_analyst_and_in_the_report() -> None:
    screen = "# the page at http://shoplite/ when the test failed\n- listitem: No products"
    case = _case(method="GET", path="/", status=200, kind="page", response_body=screen)
    assert "listitem: No products" in evidence.transcript(case)
    text = evidence.section(case, ["failed"])
    assert "**What the page showed**" in text
    assert text.count("listitem: No products") == 1


def test_what_was_typed_into_secret_fields_is_masked() -> None:
    shown = (
        '- textbox "Password": hunter2\n- textbox "Email": a@b.c\n- textbox "API key" [active]: k1'
    )
    assert sp._mask_fields(shown) == (
        '- textbox "Password": ***\n- textbox "Email": a@b.c\n- textbox "API key" [active]: ***'
    )
