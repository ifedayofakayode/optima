"""A payment must start exactly one plan, for the person who paid, and only if it was really paid."""
import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.deps import get_auth_context
from app.main import app
from app.routers import payments as routes
from services import payments

ADA, OBI = "user-ada", "user-obi"


class Query:
    def __init__(self, rows, broken=False):
        self.rows, self.filters, self.new, self.broken = rows, {}, None, broken

    def select(self, *_): return self
    def limit(self, *_): return self

    def eq(self, column, value):
        self.filters[column] = value
        return self

    def insert(self, row):
        self.new = row
        return self

    def execute(self):
        if self.broken:
            raise RuntimeError("database is down")
        if self.new:
            self.rows.append(dict(self.new))
        return SimpleNamespace(data=[r for r in self.rows if all(r.get(k) == v for k, v in self.filters.items())])


class FakeAdmin:
    """Stands in for Supabase. activate_payment follows migrations/001_secure_payments.sql."""

    def __init__(self):
        self.rows, self.expiry, self.broken = [], {}, False

    def table(self, name):
        assert name == "payments", "plans must only change through activate_payment"
        return Query(self.rows, self.broken)

    def rpc(self, name, values):
        assert name == "activate_payment"
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=[self._activate(**values)]))

    def _activate(self, p_reference, p_days):
        payment = next(r for r in self.rows if r["reference"] == p_reference)
        user = payment["user_id"]
        if payment["status"] == "success":
            return {"outcome": "already_active", "new_expiry": self.expiry[user].isoformat()}
        now = datetime.now(timezone.utc)
        self.expiry[user] = max(self.expiry.get(user, now), now) + timedelta(days=p_days)
        payment["status"] = "success"
        return {"outcome": "activated", "new_expiry": self.expiry[user].isoformat()}

    def days(self, user=ADA):
        return round((self.expiry[user] - datetime.now(timezone.utc)).total_seconds() / 86400) if user in self.expiry else 0


@pytest.fixture
def admin(monkeypatch):
    fake = FakeAdmin()
    fake.rows += [
        dict(user_id=ADA, reference="r1", plan_code="weekly", amount_kobo=150_000, currency="NGN", status="pending"),
        dict(user_id=ADA, reference="polar-c1", plan_code="monthly", amount_kobo=1200, currency="USD", status="pending"),
    ]
    monkeypatch.setattr(routes, "admin_client", lambda: fake)
    monkeypatch.setenv("PAYSTACK_SECRET_KEY", "sk_test_x")
    monkeypatch.setenv("PAYSTACK_WEBHOOK_SECRET", "whsec_test")
    monkeypatch.setenv("POLAR_ACCESS_TOKEN", "token")
    monkeypatch.setenv("POLAR_WEBHOOK_SECRET", "whsec_" + base64.b64encode(b"secret-key").decode())
    return fake


@pytest.fixture
def web(admin):
    user = SimpleNamespace(id=ADA, email="ada@example.com")
    app.dependency_overrides[get_auth_context] = lambda: SimpleNamespace(user=user, supabase=None)
    yield TestClient(app), user
    app.dependency_overrides.clear()


def provider(monkeypatch, status_code=200, method="get", **data):
    """Makes Paystack or Polar give a set reply."""
    def reply(*_, **sent):
        reply.sent = sent.get("json")
        if status_code is None:
            raise ConnectionError("no network")
        return SimpleNamespace(status_code=status_code, json=lambda: data)
    monkeypatch.setattr(payments.requests, method, reply)
    return reply


def paystack(monkeypatch, status="success", amount=150_000, currency="NGN"):
    provider(monkeypatch, status=True, data={"status": status, "amount": amount, "currency": currency})


def paystack_message(client, reference="r1", secret="whsec_test"):
    body = json.dumps({"event": "charge.success", "data": {"reference": reference}}).encode()
    stamp = str(int(time.time()))
    signature = hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha512).hexdigest()
    return client.post("/api/payments/webhook", content=body,
                       headers={"Paystack-Signature": f"t={stamp},v1=whk_1:{signature}"})


def polar_message(client, body):
    body, stamp = json.dumps(body).encode(), str(int(time.time()))
    signature = hmac.new(b"secret-key", f"m1.{stamp}.".encode() + body, hashlib.sha256).digest()
    return client.post("/api/payments/polar-webhook", content=body, headers={
        "webhook-id": "m1", "webhook-timestamp": stamp,
        "webhook-signature": "v1," + base64.b64encode(signature).decode()})


def test_return_page_and_repeated_messages_count_once(web, admin, monkeypatch):
    client, _ = web
    paystack(monkeypatch)
    assert client.get("/api/payments/verify?reference=r1").status_code == 200
    for _ in range(3):
        assert paystack_message(client).status_code == 200
        assert client.get("/api/payments/verify?reference=r1").status_code == 200
    assert admin.days() == 7


def test_message_alone_starts_the_plan(web, admin, monkeypatch):
    paystack(monkeypatch)
    assert paystack_message(web[0]).status_code == 200
    assert admin.days() == 7


@pytest.mark.parametrize("wrong", [
    {"amount": 100}, {"currency": "USD"}, {"status": "abandoned"}, {"status": "failed"}, {"status": "reversed"},
])
def test_unpaid_or_wrong_amount_starts_nothing(web, admin, monkeypatch, wrong):
    paystack(monkeypatch, **wrong)
    assert web[0].get("/api/payments/verify?reference=r1").status_code == 400
    assert paystack_message(web[0]).status_code == 200  # received, but nothing to do
    assert admin.days() == 0


def test_cannot_use_someone_elses_payment(web, admin, monkeypatch):
    client, user = web
    user.id = OBI
    paystack(monkeypatch)
    provider(monkeypatch, status="succeeded")
    for reference in ("r1", "polar-c1"):
        reply = client.get(f"/api/payments/verify?reference={reference}")
        assert reply.status_code == 400 and "different account" in reply.json()["detail"]
    assert admin.expiry == {}


@pytest.mark.parametrize("reference", ["unknown", "polar-unknown"])
def test_payment_without_a_record_starts_nothing(web, admin, monkeypatch, reference):
    provider(monkeypatch, status="succeeded", data={"status": "success", "amount": 150_000, "currency": "NGN"})
    assert web[0].get(f"/api/payments/verify?reference={reference}").status_code == 400
    assert admin.expiry == {}


def test_forged_message_is_rejected(web, admin, monkeypatch):
    paystack(monkeypatch)
    assert paystack_message(web[0], secret="wrong").status_code == 400
    assert admin.days() == 0


@pytest.mark.parametrize("status_code", [None, 500, 401])
def test_provider_problem_is_retried_not_lost(web, admin, monkeypatch, status_code):
    client, _ = web
    provider(monkeypatch, status_code=status_code)
    assert paystack_message(client).status_code == 503  # asks Paystack to send it again
    reply = client.get("/api/payments/verify?reference=r1")
    assert reply.status_code == 503 and "don't need to pay again" in reply.json()["detail"]
    paystack(monkeypatch)
    assert paystack_message(client).status_code == 200
    assert admin.days() == 7


def test_database_problem_is_retried_not_lost(web, admin, monkeypatch):
    paystack(monkeypatch)
    admin.broken = True
    assert paystack_message(web[0]).status_code == 503


def test_polar_payment(web, admin, monkeypatch):
    client, _ = web
    provider(monkeypatch, status="open")
    client.get("/api/payments/verify?reference=polar-c1")
    assert admin.days() == 0
    provider(monkeypatch, status="succeeded")
    for body in ({"type": "order.paid", "data": {"checkout_id": "c1"}},
                 {"type": "checkout.updated", "data": {"id": "c1", "status": "succeeded"}}):
        assert polar_message(client, body).status_code == 200
    assert admin.days() == 30


def test_checkout_is_recorded_before_anyone_pays(web, admin, monkeypatch):
    sent = provider(monkeypatch, method="post", status=True, data={"authorization_url": "https://pay.example"})
    reply = web[0].post("/api/payments/initialize", json={"plan_code": "monthly", "amount": 1})
    row = admin.rows[-1]
    assert reply.status_code == 200 and row["reference"] == reply.json()["reference"]
    assert (row["user_id"], row["amount_kobo"], row["currency"], row["status"]) == (ADA, 450_000, "NGN", "pending")
    assert sent.sent["amount"] == 450_000 and sent.sent["currency"] == "NGN"


@pytest.mark.parametrize("currency", ["NGN", "USD"])
def test_nobody_is_sent_to_pay_if_it_cannot_be_recorded(web, admin, monkeypatch, currency):
    monkeypatch.setenv("POLAR_PRODUCT_WEEKLY", "p0")
    monkeypatch.setenv("POLAR_PRODUCT_MONTHLY", "p1")
    provider(monkeypatch, method="post", status=True, id="c9", url="https://pay.example",
             data={"authorization_url": "https://pay.example"})
    admin.broken = True
    reply = web[0].post("/api/payments/initialize", json={"plan_code": "monthly", "currency": currency})
    assert reply.status_code == 502 and "not been charged" in reply.json()["detail"]


def test_missing_server_key_is_a_clear_error(web, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr("app.deps.SUPABASE_SERVICE_ROLE_KEY", None)
    reply = web[0].get("/api/payments/verify?reference=r1")
    assert reply.status_code == 503 and "available" in reply.json()["detail"]


def test_dollars_are_only_offered_when_polar_is_set_up(web, admin, monkeypatch):
    client, _ = web
    monkeypatch.setattr(routes.geo, "region_for_ip", lambda ip: "international")
    for name in ("POLAR_PRODUCT_WEEKLY", "POLAR_PRODUCT_MONTHLY"):
        monkeypatch.delenv(name, raising=False)
    plans = client.get("/api/payments/plans").json()
    assert list(plans["prices"]) == ["NGN"] and plans["first"] == "NGN"
    assert client.post("/api/payments/initialize", json={"plan_code": "weekly", "currency": "USD"}).status_code == 400
    monkeypatch.setenv("POLAR_PRODUCT_WEEKLY", "p0")
    monkeypatch.setenv("POLAR_PRODUCT_MONTHLY", "p1")
    plans = client.get("/api/payments/plans").json()
    assert plans["first"] == "USD" and [p["price"] for p in plans["prices"]["USD"]] == [5, 12]


def test_90_days_is_off_sale(web, admin):
    client, _ = web
    assert [p["code"] for p in client.get("/api/payments/plans").json()["prices"]["NGN"]] == ["weekly", "monthly"]
    assert client.post("/api/payments/initialize", json={"plan_code": "quarterly"}).status_code == 400
