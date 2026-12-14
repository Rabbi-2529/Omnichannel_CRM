"""Billing and subscriptions (Phase 10): limits, invoices, online payment, reminders, expiry.

Done when: an expired company sees only the billing page, and a successful payment brings it back
by itself. bKash, SSLCommerz and the platform SMS API are fakes (httpx.MockTransport): no test
talks to a real gateway, moves money or sends an SMS or email.
"""

import datetime as dt
import json
from decimal import Decimal
from urllib.parse import parse_qs

import httpx
import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.billing import jobs, limits, services
from apps.billing.models import BillingReminder, Invoice, Payment, UsageCounter
from apps.channels import http as channel_http
from apps.channels import services as channel_services
from apps.channels.adapters.base import InboundMessage
from apps.companies.models import Company, Plan, Subscription
from apps.companies.services import end_of_day, expire_due_subscriptions
from apps.core import platform
from apps.core.models import AuditLog, PlatformSettings
from apps.inbox import services as inbox
from apps.inbox.models import Attachment, Message
from apps.notifications.models import Notification
from apps.rbac.services import get_or_create_root_roles

from .conftest import PASSWORD, logged_in

S = Subscription.Status


# --- Fixtures -------------------------------------------------------------------------------------
@pytest.fixture
def priced(plan):
    plan.price_monthly = Decimal("1000")
    plan.price_yearly = Decimal("10000")
    plan.features = {"telegram": True, "sms": True, "website_chat": True, "campaigns": True}
    plan.max_channels = 10
    plan.save()
    return plan


@pytest.fixture
def pro(db):
    return Plan.objects.create(
        name="Pro", code="pro", price_monthly=Decimal("3000"), max_users=20, max_channels=10,
        features={"telegram": True, "sms": True, "website_chat": True, "campaigns": True},
    )  # fmt: skip


@pytest.fixture
def lite(db):
    return Plan.objects.create(
        name="Lite", code="lite", price_monthly=Decimal("500"), max_users=1, max_channels=1,
        features={"telegram": True},
    )  # fmt: skip


def paid_for(company, *, days_left=20, days_used=10, price=Decimal("1000"), plan=None):
    """The company's subscription becomes a paid period with `days_left` to go."""
    now = timezone.now()
    company.subscriptions.all().delete()
    company.status = Company.Status.ACTIVE
    if plan is not None:
        company.plan = plan
    company.save()
    return Subscription.objects.create(
        company=company,
        plan=company.plan,
        status=S.ACTIVE,
        starts_at=now - dt.timedelta(days=days_used),
        ends_at=now + dt.timedelta(days=days_left),
        price=price,
    )


def expire(company):
    company.subscriptions.update(status=S.EXPIRED, ends_at=timezone.now() - dt.timedelta(days=10))
    company.status = Company.Status.EXPIRED
    company.save()


@pytest.fixture
def gateways_on(db):
    """Root turned both gateways on (sandbox, made-up merchant details)."""
    row = platform.load()
    row.pk = 1
    row.bkash_enabled = row.sslcommerz_enabled = True
    row.bkash_app_key, row.bkash_app_secret = "test-app-key", "test-app-secret"
    row.bkash_username, row.bkash_password = "test-merchant", "test-merchant-pw"
    row.sslcommerz_store_id, row.sslcommerz_store_password = "teststore", "teststore-pw"
    row.save()
    platform.clear_cache()
    return row


class FakeGateways:
    """bKash tokenized checkout and SSLCommerz v4, as far as these tests need them."""

    def __init__(self):
        self.calls = []
        self.bkash = {}  # paymentID -> state
        self.approved = True  # the payer entered the PIN on bKash's page
        self.bkash_amount = None  # answer with another amount (a tampered payment)
        self.ssl = {}  # tran_id -> amount
        self.ssl_valid = True
        self.risky = False

    def __call__(self, request):
        path = request.url.path
        self.calls.append(path)
        if "/tokenized/checkout/" in path:
            return self._bkash(request, path)
        return self._sslcommerz(request, path)

    def _bkash(self, request, path):
        body = json.loads(request.content or b"{}")
        if path.endswith("/token/grant"):
            ok = (
                request.headers.get("username") == "test-merchant"
                and body.get("app_secret") == "test-app-secret"
            )
            return httpx.Response(200, json={"id_token": "tok-1"} if ok else {"statusCode": "2001"})
        assert request.headers["Authorization"] == "tok-1"
        if path.endswith("/create"):
            pid = f"TR00{len(self.bkash) + 1}"
            self.bkash[pid] = {
                "amount": body["amount"],
                "invoice": body["merchantInvoiceNumber"],
                "state": "Initiated",
            }
            return httpx.Response(
                200,
                json={"statusCode": "0000", "paymentID": pid, "bkashURL": f"https://bkash.test/pay/{pid}"},
            )
        payment = self.bkash[body["paymentID"]]
        if path.endswith("/execute"):
            if payment["state"] != "Initiated" or not self.approved:
                return httpx.Response(
                    200, json={"statusCode": "2056", "statusMessage": "Invalid Payment State"}
                )
            payment["state"] = "Completed"
        answer = {
            "statusCode": "0000",
            "paymentID": body["paymentID"],
            "transactionStatus": payment["state"],
            "amount": self.bkash_amount or payment["amount"],
            "currency": "BDT",
            "merchantInvoiceNumber": payment["invoice"],
            "trxID": "9BK7X2" if payment["state"] == "Completed" else "",
        }
        return httpx.Response(200, json=answer)

    def _sslcommerz(self, request, path):
        if path.endswith("/gwprocess/v4/api.php"):
            data = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            assert data["store_passwd"] == "teststore-pw"
            self.ssl[data["tran_id"]] = data["total_amount"]
            return httpx.Response(
                200,
                json={"status": "SUCCESS", "GatewayPageURL": "https://ssl.test/pay/1", "sessionkey": "SK-1"},
            )
        if path.endswith("/validationserverAPI.php"):
            if not self.ssl_valid or request.url.params["val_id"] != "VAL-1":
                return httpx.Response(200, json={"status": "INVALID_TRANSACTION"})
            tran_id = next(iter(self.ssl))
            return httpx.Response(
                200,
                json={
                    "status": "VALID",
                    "tran_id": tran_id,
                    "amount": self.ssl[tran_id],
                    "currency": "BDT",
                    "bank_tran_id": "BANK-77",
                    "card_type": "VISA-Dutch Bangla",
                    "risk_level": "1" if self.risky else "0",
                },
            )
        return httpx.Response(404)


@pytest.fixture
def fake_gateways(gateways_on):
    fake = FakeGateways()
    channel_http.transport = httpx.MockTransport(fake)
    yield fake
    channel_http.transport = None


@pytest.fixture
def root(root_user, no_root_2fa):
    return logged_in(root_user)


def run(capture, func, *args, **kwargs):
    with capture(execute=True):
        return func(*args, **kwargs)


# --- Done when: expired -> only the billing page -> pays -> back by itself ---------------------------
def test_expired_company_sees_only_billing_and_a_bkash_payment_brings_it_back(
    company, owner, agent, priced, fake_gateways, client, django_capture_on_commit_callbacks
):
    expire(company)
    boss = logged_in(owner)
    for page in ("/app/", reverse("app:inbox"), reverse("app:settings")):
        assert boss.get(page)["Location"] == reverse("app:settings_billing"), page
    home = boss.get(reverse("app:settings_billing"))
    assert home.status_code == 200 and "Your subscription has expired" in home.content.decode()
    assert home.context["settings_menu"] == []  # nothing else to open
    # The agent cannot do anything (billing is the owner's).
    assert logged_in(agent).get(reverse("app:settings_billing")).status_code in (302, 403)

    made = boss.post(reverse("app:billing_invoice_create"), {"plan": priced.code, "months": 1})
    invoice = Invoice.objects.get(company=company)
    assert made["Location"] == reverse("app:billing_invoice", args=[invoice.public_id])
    assert invoice.kind == Invoice.Kind.NEW and invoice.amount == Decimal("1000.00")
    assert invoice.number.startswith(f"INV-{timezone.localdate().year}-")

    page = boss.get(made["Location"]).content.decode()
    assert "Pay ৳1,000 with bKash" in page and "Card, mobile or internet banking" in page

    to_gateway = boss.post(reverse("app:billing_pay", args=[invoice.public_id]), {"gateway": "bkash"})
    assert to_gateway["Location"] == "https://bkash.test/pay/TR001"
    payment = Payment.objects.get(invoice=invoice)
    assert payment.status == Payment.Status.PENDING and payment.gateway_ref == "TR001"

    # bKash sends the payer back (no login needed); we execute and check with bKash's API.
    back = run(
        django_capture_on_commit_callbacks,
        client.get,
        reverse("webhooks:payment_bkash"),
        {"paymentID": "TR001", "status": "success"},
    )
    assert back["Location"] == f"{made['Location']}?payment={payment.public_id}"
    payment.refresh_from_db()
    invoice.refresh_from_db()
    company.refresh_from_db()
    assert payment.status == Payment.Status.SUCCEEDED and payment.transaction_id == "9BK7X2"
    assert invoice.status == Invoice.Status.PAID and company.status == Company.Status.ACTIVE
    sub = company.subscriptions.first()
    assert sub.status == S.ACTIVE and sub.price == Decimal("1000.00") and sub.pk == invoice.subscription_id
    assert sub.ends_at == services.period_end(company, sub.starts_at, 1)
    # Everyone works again, and the owner got a receipt.
    assert boss.get("/app/").status_code == 200
    assert logged_in(agent).get(reverse("app:inbox")).status_code == 200
    assert any("Payment received" in m.subject or "receipt" in m.subject.lower() for m in mail.outbox)
    assert AuditLog.objects.filter(action="billing.invoice_paid", company=company).exists()
    result = boss.get(f"{made['Location']}?payment={payment.public_id}").content.decode()
    assert "Payment received. Thank you!" in result


def test_a_forged_or_unpaid_bkash_return_changes_nothing(company, owner, priced, fake_gateways, client):
    expire(company)
    invoice = services.create_invoice(company, priced, 1)
    services.start_payment(invoice, "bkash")
    fake_gateways.approved = False  # the payer never entered the PIN, but the URL says success
    client.get(reverse("webhooks:payment_bkash"), {"paymentID": "TR001", "status": "success"})
    company.refresh_from_db()
    assert company.status == Company.Status.EXPIRED
    assert Payment.objects.get().status == Payment.Status.PENDING  # the 5-minute check settles it
    # An unknown payment is not even looked at.
    assert (
        client.get(reverse("webhooks:payment_bkash"), {"paymentID": "NOPE", "status": "success"}).status_code
        == 404
    )


def test_a_bkash_answer_with_another_amount_is_refused(company, priced, fake_gateways, client):
    expire(company)
    invoice = services.create_invoice(company, priced, 1)
    services.start_payment(invoice, "bkash")
    fake_gateways.bkash_amount = "1.00"
    client.get(reverse("webhooks:payment_bkash"), {"paymentID": "TR001", "status": "success"})
    payment = Payment.objects.get()
    assert payment.status == Payment.Status.FAILED and "amount" in payment.error
    company.refresh_from_db()
    assert company.status == Company.Status.EXPIRED


def test_cancel_on_bkash_then_success_later_still_counts(company, priced, fake_gateways, client):
    expire(company)
    invoice = services.create_invoice(company, priced, 1)
    services.start_payment(invoice, "bkash")
    client.get(reverse("webhooks:payment_bkash"), {"paymentID": "TR001", "status": "cancel"})
    assert Payment.objects.get().status == Payment.Status.CANCELLED
    client.get(reverse("webhooks:payment_bkash"), {"paymentID": "TR001", "status": "success"})
    assert Payment.objects.get().status == Payment.Status.SUCCEEDED  # money taken wins
    company.refresh_from_db()
    assert company.status == Company.Status.ACTIVE


def test_sslcommerz_ipn_reactivates_and_the_browser_return_does_not_pay_twice(
    company, owner, priced, fake_gateways, client
):
    expire(company)
    invoice = services.create_invoice(company, priced, 3)
    url = services.start_payment(invoice, "sslcommerz")
    assert url == "https://ssl.test/pay/1"
    payment = Payment.objects.get()
    ipn = client.post(
        reverse("webhooks:payment_sslcommerz"),
        {"tran_id": payment.tran_id, "val_id": "VAL-1", "status": "VALID"},
    )
    assert ipn.status_code == 200
    payment.refresh_from_db()
    company.refresh_from_db()
    assert payment.status == Payment.Status.SUCCEEDED and payment.method == "VISA-Dutch Bangla"
    assert company.status == Company.Status.ACTIVE
    back = client.post(
        reverse("webhooks:payment_sslcommerz_return") + "?result=success",
        {"tran_id": payment.tran_id, "val_id": "VAL-1"},
    )
    assert back.status_code == 302
    assert Subscription.objects.filter(company=company, status=S.ACTIVE).count() == 1
    assert not AuditLog.objects.filter(action="billing.paid_twice").exists()
    sub = company.subscriptions.first()
    assert sub.ends_at == services.period_end(company, sub.starts_at, 3)


def test_sslcommerz_forged_ipn_and_risky_payments_do_not_reactivate(company, priced, fake_gateways, client):
    expire(company)
    invoice = services.create_invoice(company, priced, 1)
    services.start_payment(invoice, "sslcommerz")
    payment = Payment.objects.get()
    client.post(reverse("webhooks:payment_sslcommerz"), {"tran_id": payment.tran_id, "val_id": "FORGED"})
    payment.refresh_from_db()
    assert payment.status == Payment.Status.FAILED
    company.refresh_from_db()
    assert company.status == Company.Status.EXPIRED
    # Risky (risk_level 1): kept waiting for a person to check, not paid.
    fake_gateways.risky = True
    second = services.create_invoice(company, priced, 1)
    services.start_payment(second, "sslcommerz")
    payment = second.payments.get()
    fake_gateways.ssl = {payment.tran_id: "1000.00"}
    client.post(reverse("webhooks:payment_sslcommerz"), {"tran_id": payment.tran_id, "val_id": "VAL-1"})
    payment.refresh_from_db()
    assert payment.status == Payment.Status.PENDING and "risky" in payment.error
    assert client.post(reverse("webhooks:payment_sslcommerz"), {"tran_id": "unknown"}).status_code == 404


def test_pending_payment_is_settled_by_the_five_minute_check(company, priced, fake_gateways):
    expire(company)
    invoice = services.create_invoice(company, priced, 1)
    services.start_payment(invoice, "bkash")  # the payer paid, but never came back to us
    Payment.objects.update(created_at=timezone.now() - dt.timedelta(minutes=10))
    assert jobs.check_pending_payments() == 1
    company.refresh_from_db()
    assert company.status == Company.Status.ACTIVE
    # A payment never finished for a day is closed as failed.
    second = services.create_invoice(company, priced, 1)
    services.start_payment(second, "bkash")
    fake_gateways.approved = False
    Payment.objects.filter(invoice=second).update(created_at=timezone.now() - dt.timedelta(hours=25))
    jobs.check_pending_payments()
    assert second.payments.get().status == Payment.Status.FAILED


def test_no_gateway_configured_means_no_online_payment(company, owner, priced):
    expire(company)
    invoice = services.create_invoice(company, priced, 1)
    page = logged_in(owner).get(reverse("app:billing_invoice", args=[invoice.public_id])).content.decode()
    assert "Online payment is not set up yet" in page
    with pytest.raises(services.BillingError):
        services.start_payment(invoice, "bkash")


# --- Renewal, upgrade, downgrade --------------------------------------------------------------------
def test_renewal_starts_when_the_paid_period_ends(company, priced):
    current = paid_for(company, days_left=5)
    offer = services.quote(company, priced, 1)
    assert offer.kind == Invoice.Kind.RENEWAL and offer.amount == Decimal("1000.00")
    invoice = services.create_invoice(company, priced, 1)
    services.record_manual_payment(invoice, amount=Decimal("1000"), method="Bank transfer")
    new = company.subscriptions.first()
    assert new.starts_at == current.ends_at + dt.timedelta(seconds=1)
    assert new.ends_at == services.period_end(company, new.starts_at, 1)
    current.refresh_from_db()
    assert current.status == S.ACTIVE  # the running period is not touched
    # Already renewed: no reminder for the period that ends soon.
    assert jobs.send_reminders(timezone.now()) == 0


def test_yearly_price_is_used_for_twelve_months(company, priced):
    assert services.price_for(priced, 12) == Decimal("10000.00")
    assert services.price_for(priced, 6) == Decimal("6000.00")


def test_upgrade_takes_off_the_unused_paid_time(company, priced, pro):
    old = paid_for(company, days_left=15, days_used=15, price=Decimal("1000"))
    offer = services.quote(company, pro, 1)
    assert offer.kind == Invoice.Kind.CHANGE
    assert Decimal("495") <= offer.credit <= Decimal("500")
    assert offer.amount == Decimal("3000.00") - offer.credit
    invoice = services.create_invoice(company, pro, 1)
    services.record_manual_payment(invoice, amount=invoice.amount, method="Cash")
    company.refresh_from_db()
    old.refresh_from_db()
    assert company.plan == pro and company.limit("max_users") == 20
    assert old.ends_at <= timezone.now() and old.price == Decimal("1000") - invoice.credit
    new = company.subscriptions.first()
    assert new.plan == pro and new.price == Decimal("3000.00")


def test_downgrade_turns_leftover_credit_into_days_and_only_warns(
    company, owner, make_user, priced, pro, lite
):
    paid_for(company, plan=pro, days_left=30, days_used=0, price=Decimal("3000"))
    make_user(company, "agent")  # two users: Lite allows one
    offer = services.quote(company, lite, 1)
    assert offer.amount == 0 and 140 <= offer.extra_days <= 150
    assert any("Users" in warning for warning in offer.warnings)
    invoice = services.create_invoice(company, lite, 1)
    page = logged_in(owner).get(reverse("app:billing_invoice", args=[invoice.public_id])).content.decode()
    assert "Confirm the change" in page
    logged_in(owner).post(reverse("app:billing_confirm", args=[invoice.public_id]))
    company.refresh_from_db()
    assert company.plan == lite and company.users.count() == 2  # nobody removed
    new = company.subscriptions.first()
    assert new.ends_at == services.period_end(company, new.starts_at, 1, invoice.extra_days)
    assert Payment.objects.get().gateway == Payment.Gateway.CREDIT


def test_changing_plan_cancels_a_period_paid_in_advance(company, priced, pro):
    paid_for(company, days_left=3)
    renewal = services.create_invoice(company, priced, 1)
    services.record_manual_payment(renewal, amount=renewal.amount, method="Bank transfer")
    advance = company.subscriptions.first()
    assert advance.starts_at > timezone.now()
    change = services.create_invoice(company, pro, 1)
    assert change.kind == Invoice.Kind.CHANGE and change.credit > Decimal("1000")  # both periods count
    services.record_manual_payment(change, amount=change.amount, method="Bank transfer")
    advance.refresh_from_db()
    assert advance.status == S.CANCELLED
    newest = company.subscriptions.first()
    assert newest.plan == pro and newest.status == S.ACTIVE  # the new period is the newest one


def test_one_open_invoice_at_a_time_and_numbers_count_up(company, priced, pro):
    first = services.create_invoice(company, priced, 1)
    second = services.create_invoice(company, pro, 3)
    first.refresh_from_db()
    assert first.status == Invoice.Status.VOID and second.number in first.note
    assert int(second.number.rsplit("-", 1)[1]) == int(first.number.rsplit("-", 1)[1]) + 1
    with pytest.raises(services.BillingError):
        services.create_invoice(company, priced, 13)


def test_paid_twice_is_kept_and_root_is_told(company, priced, fake_gateways, root_user, client):
    expire(company)
    invoice = services.create_invoice(company, priced, 1)
    services.start_payment(invoice, "bkash")
    services.record_manual_payment(invoice, amount=invoice.amount, method="Bank transfer")
    client.get(reverse("webhooks:payment_bkash"), {"paymentID": "TR001", "status": "success"})
    assert Payment.objects.filter(status=Payment.Status.SUCCEEDED).count() == 2
    assert Subscription.objects.filter(company=company, status=S.ACTIVE).count() == 1
    assert AuditLog.objects.filter(action="billing.paid_twice").exists()


def test_invoice_print_page_and_pdf_link(company, owner, priced):
    invoice = services.create_invoice(company, priced, 1)
    boss = logged_in(owner)
    printed = boss.get(reverse("app:billing_invoice_pdf", args=[invoice.public_id]) + "?print=1")
    assert printed.status_code == 200 and invoice.number in printed.content.decode()
    download = boss.get(reverse("app:billing_invoice_pdf", args=[invoice.public_id]))
    assert download.status_code == 200
    assert download["Content-Type"].startswith(("application/pdf", "text/html"))


def test_agent_and_admin_cannot_open_billing(company, make_user, priced):
    invoice = services.create_invoice(company, priced, 1)
    for role in ("admin", "agent"):
        client = logged_in(make_user(company, role))
        assert client.get(reverse("app:settings_billing")).status_code == 403
        assert (
            client.post(
                reverse("app:billing_pay", args=[invoice.public_id]), {"gateway": "bkash"}
            ).status_code
            == 403
        )


def test_company_cancels_its_open_invoice(company, owner, priced):
    invoice = services.create_invoice(company, priced, 1)
    logged_in(owner).post(reverse("app:billing_invoice_cancel", args=[invoice.public_id]))
    invoice.refresh_from_db()
    assert invoice.status == Invoice.Status.VOID


def test_billing_page_shows_plans_quote_and_meters(company, owner, priced, pro):
    paid_for(company, days_left=10)
    boss = logged_in(owner)
    page = boss.get(reverse("app:settings_billing")).content.decode()
    assert "Pro" in page and 'id="billing-quote"' in page and "Messages sent this month" in page
    quote = boss.get(reverse("app:billing_quote"), {"plan": "pro", "months": 3}).content.decode()
    assert "Unused paid time" in quote and "Starts as soon as it is paid" in quote


# --- Root ---------------------------------------------------------------------------------------------
def test_root_records_a_bank_transfer_and_the_company_comes_back(company, root, priced):
    expire(company)
    invoice = services.create_invoice(company, priced, 1)
    url = reverse("root:billing_invoice", args=[invoice.public_id])
    wrong = root.post(url, {"action": "pay", "amount": "500", "method": "Bank transfer", "reference": "TT-1"})
    assert wrong.status_code == 200 and "full amount" in wrong.content.decode()
    done = root.post(url, {"action": "pay", "amount": "1000", "method": "Bank transfer", "reference": "TT-1"})
    assert done.status_code == 302
    company.refresh_from_db()
    assert company.status == Company.Status.ACTIVE
    payment = Payment.objects.get()
    assert payment.gateway == Payment.Gateway.MANUAL and payment.transaction_id == "TT-1"
    assert root.get(reverse("root:billing")).status_code == 200
    assert root.get(reverse("root:company_detail", args=[company.public_id])).status_code == 200


def test_root_makes_an_invoice_with_its_own_price(company, root, priced):
    url = reverse("root:company_invoice", args=[company.public_id])
    assert root.get(url).status_code == 200
    no_note = root.post(url, {"plan": priced.code, "months": 18, "price": "9999"})
    assert no_note.status_code == 200 and not Invoice.objects.exists()
    root.post(url, {"plan": priced.code, "months": 18, "price": "9999", "note": "Partner discount"})
    invoice = Invoice.objects.get()
    assert (
        invoice.months == 18 and invoice.amount == Decimal("9999.00") and invoice.note == "Partner discount"
    )


def test_support_staff_cannot_touch_billing(company, priced, no_root_2fa):
    support = User.objects.create_root_user(
        "support@platform.test",
        "Support Person",
        password=PASSWORD,
        role=get_or_create_root_roles()["support"],
    )
    invoice = services.create_invoice(company, priced, 1)
    client = logged_in(support)
    assert client.get(reverse("root:billing")).status_code == 403
    assert (
        client.post(reverse("root:billing_invoice", args=[invoice.public_id]), {"action": "pay"}).status_code
        == 403
    )
    assert client.get(reverse("root:company_invoice", args=[company.public_id])).status_code == 403


def test_root_settings_keep_gateway_secrets(root, gateways_on):
    from .test_root_panel import _settings_data

    page = root.get(reverse("root:settings")).content.decode()
    assert "test-app-secret" not in page and "teststore-pw" not in page
    saved = _settings_data(
        bkash_enabled="on", bkash_app_key="test-app-key", bkash_username="test-merchant", grace_days=5
    )
    root.post(reverse("root:settings"), saved)
    row = PlatformSettings.objects.get()
    assert row.bkash_app_secret == "test-app-secret" and row.grace_days == 5  # blank keeps the saved one
    refused = root.post(
        reverse("root:settings"), _settings_data(sslcommerz_enabled="on", sslcommerz_store_id="")
    )
    assert refused.status_code == 200 and "Fill in the store ID" in refused.content.decode()


# --- Monthly messages ---------------------------------------------------------------------------------
@pytest.fixture
def telegram(company, owner, priced):
    return channel_services.create_channel(
        company, channel_type="telegram", name="Bot", credentials={"bot_token": "1:A"}, settings={},
        external_id="555", by=owner,
    )  # fmt: skip


def customer_writes(channel, text="Hello", n="1"):
    return inbox.receive(
        channel,
        InboundMessage(
            identity_type="telegram", external_user_id="4242", name="Jamal",
            provider_message_id=f"{n}:{timezone.now().timestamp()}", body=text,
        ),
    )  # fmt: skip


def allow_messages(company, n):
    company.limit_overrides = {**company.limit_overrides, "monthly_messages": n}
    company.save(update_fields=["limit_overrides"])


def test_replies_stop_at_the_monthly_limit_but_customers_still_get_through(company, owner, telegram):
    allow_messages(company, 2)
    conversation = customer_writes(telegram).conversation
    inbox.send_message(conversation, user=owner, body="one")
    inbox.send_message(conversation, user=owner, body="two")
    with pytest.raises(inbox.SendRefused) as refused:
        inbox.send_message(conversation, user=owner, body="three")
    assert "used up" in str(refused.value) and "upgrade" in str(refused.value).lower()
    assert inbox.send_bot_message(conversation, "Hi from the bot") is None  # quietly skipped
    customer_writes(telegram, "still here", n="2")  # customers are never blocked
    assert conversation.messages.filter(direction=Message.Direction.IN).count() == 2
    assert limits.messages_used(company) == 2 == limits.counted_messages(company, limits.month_of(company))
    # A note to colleagues is not a message to the customer.
    assert limits.meters(company)[3].state == "full"


def test_a_message_refused_at_once_goes_back_to_the_month(company, owner, telegram):
    allow_messages(company, 1)
    conversation = customer_writes(telegram).conversation
    message = inbox.send_message(conversation, user=owner, body="one")
    assert limits.messages_left(company) == 0
    inbox.set_message_status(message, "failed", error="bad chat")
    assert limits.messages_left(company) == 1


def test_the_counter_starts_from_what_was_sent_and_a_new_month_starts_at_zero(company, owner, telegram):
    conversation = customer_writes(telegram).conversation
    inbox.send_message(conversation, user=owner, body="before the counter")
    UsageCounter.objects.all().delete()  # as on the first day after this update
    assert limits.messages_used(company) == 1
    last_month = limits.month_of(company) - dt.timedelta(days=1)
    UsageCounter.objects.create(
        company=company, month=last_month.replace(day=1), metric="messages_out", value=99
    )
    assert limits.messages_used(company) == 1


def test_channel_outside_the_plan_cannot_reply(company, owner, telegram, priced):
    conversation = customer_writes(telegram).conversation
    priced.features = {"sms": True}
    priced.save()
    company.refresh_from_db()
    with pytest.raises(inbox.SendRefused) as refused:
        inbox.send_message(conversation, user=owner, body="hi")
    assert "not part of your plan" in str(refused.value)
    assert customer_writes(telegram, n="2").conversation == conversation  # still arrives


def test_storage_full_blocks_agent_files_only(company, owner, telegram):
    from django.core.files.uploadedfile import SimpleUploadedFile

    company.limit_overrides = {"storage_mb": 1}
    company.save(update_fields=["limit_overrides"])
    conversation = customer_writes(telegram).conversation
    Attachment.objects.create(
        company=company, message=conversation.messages.first(), original_name="x.bin", size=limits.MB
    )
    with pytest.raises(inbox.SendRefused) as refused:
        inbox.send_message(
            conversation, user=owner, body="file", files=[SimpleUploadedFile("a.txt", b"hello")]
        )
    assert "storage is full" in str(refused.value)
    inbox.send_message(conversation, user=owner, body="text still goes")


def test_campaign_needs_enough_messages_left(company, owner, priced):
    from apps.campaigns.models import Campaign
    from apps.campaigns.services import CampaignError, launch
    from apps.crm.models import Contact

    sms = channel_services.create_channel(
        company, channel_type="sms", name="SMS", by=owner, settings={},
        credentials={"api_url": "https://sms.test/api", "api_key": "k", "sender_id": "8809600000000"},
    )  # fmt: skip
    for i in range(3):
        Contact.objects.create(company=company, full_name=f"C{i}", mobile=f"+8801711{i:06d}")
    allow_messages(company, 2)
    campaign = Campaign.objects.create(
        company=company,
        channel_account=sms,
        created_by=owner,
        name="Eid",
        body="Eid sale",
        add_optout_link=False,
    )
    with pytest.raises(CampaignError) as refused:
        launch(campaign, by=owner)
    assert "only 2" in str(refused.value)


# --- Reminders, grace days, expiry --------------------------------------------------------------------
@pytest.fixture
def platform_sms(db):
    """The platform's own SMS account (a fake sms_server)."""
    row = platform.load()
    row.pk = 1
    row.sms_api_url, row.sms_api_key, row.sms_sender_id = (
        "https://sms.test/api",
        "platform-key",
        "8809600000001",
    )
    row.save()
    platform.clear_cache()
    sent = []

    def fake(request):
        data = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        sent.append(data)
        return httpx.Response(200, json={"code": "445000"})

    channel_http.transport = httpx.MockTransport(fake)
    yield sent
    channel_http.transport = None


def ten_o_clock(company, days_before_end):
    """10:00 company time today, and a period ending `days_before_end` days later."""
    tz = limits.zone(company)
    now = timezone.now().astimezone(tz).replace(hour=10, minute=0, second=0, microsecond=0)
    return now, end_of_day(now.date() + dt.timedelta(days=days_before_end), company.timezone)


def test_reminders_7_3_1_days_before_with_email_sms_and_a_renewal_invoice(
    company, owner, priced, platform_sms, django_capture_on_commit_callbacks
):
    owner.mobile = "+8801712345678"
    owner.save(update_fields=["mobile"])
    now, ends = ten_o_clock(company, 7)
    sub = paid_for(company)
    Subscription.objects.filter(pk=sub.pk).update(ends_at=ends)
    early = now.replace(hour=8)
    assert run(django_capture_on_commit_callbacks, jobs.send_reminders, early) == 0  # not before 09:00
    assert run(django_capture_on_commit_callbacks, jobs.send_reminders, now) == 1
    assert run(django_capture_on_commit_callbacks, jobs.send_reminders, now) == 0  # once
    invoice = Invoice.objects.get()
    assert invoice.kind == Invoice.Kind.RENEWAL and invoice.status == Invoice.Status.OPEN
    assert any(owner.email in m.to and invoice.number in m.body for m in mail.outbox)
    assert (
        platform_sms
        and platform_sms[0]["contacts"].endswith("1712345678")
        and "7 days" in platform_sms[0]["msg"]
    )
    for days in (3, 1):
        assert (
            run(django_capture_on_commit_callbacks, jobs.send_reminders, now + dt.timedelta(days=7 - days))
            == 1
        )
    assert BillingReminder.objects.filter(subscription=sub).count() == 3
    assert Invoice.objects.count() == 1  # the same invoice each time
    # The owner sees a banner on every page meanwhile.
    page = logged_in(owner).get(reverse("app:dashboard"))
    assert page.context["billing_notice"] and "billing-notice" in page.content.decode()


def test_trial_reminder_has_no_invoice(company, owner, priced, django_capture_on_commit_callbacks):
    now, ends = ten_o_clock(company, 3)
    company.subscriptions.update(status=S.TRIAL, ends_at=ends, trial_ends_at=ends)
    company.status = Company.Status.TRIAL
    company.save()
    assert run(django_capture_on_commit_callbacks, jobs.send_reminders, now) == 1
    assert not Invoice.objects.exists()
    assert any("trial" in m.body.lower() for m in mail.outbox)


def test_grace_days_then_expiry_then_payment(
    company, owner, agent, priced, django_capture_on_commit_callbacks
):
    sub = paid_for(company, days_left=0)
    Subscription.objects.filter(pk=sub.pk).update(
        ends_at=timezone.now() - dt.timedelta(hours=1), grace_days=7
    )
    moved = run(django_capture_on_commit_callbacks, jobs.mark_past_due)
    assert moved == [company]
    sub.refresh_from_db()
    assert sub.status == S.PAST_DUE
    assert run(django_capture_on_commit_callbacks, jobs.mark_past_due) == []  # once
    company.refresh_from_db()
    assert company.status == Company.Status.ACTIVE  # still working in the grace days
    assert services.standing(company).status == "grace"
    banner = logged_in(owner).get(reverse("app:dashboard")).context["billing_notice"]
    assert banner["level"] == "danger"
    mail.outbox.clear()
    run(django_capture_on_commit_callbacks, expire_due_subscriptions, timezone.now() + dt.timedelta(days=7))
    company.refresh_from_db()
    assert company.status == Company.Status.EXPIRED
    assert mail.outbox  # the "expired" email
    assert logged_in(owner).get("/app/")["Location"] == reverse("app:settings_billing")
    invoice = services.create_invoice(company, priced, 1)
    assert invoice.kind == Invoice.Kind.NEW
    services.record_manual_payment(invoice, amount=invoice.amount, method="Cash")
    company.refresh_from_db()
    assert company.status == Company.Status.ACTIVE


def test_root_is_told_when_paid_twice(company, priced, root_user, django_capture_on_commit_callbacks):
    expire(company)
    invoice = services.create_invoice(company, priced, 1)
    services.record_manual_payment(invoice, amount=invoice.amount, method="Cash")
    second = Payment.objects.create(
        company=company, invoice=invoice, gateway="bkash", amount=invoice.amount, tran_id="P-X",
        status=Payment.Status.SUCCEEDED,
    )  # fmt: skip
    from django.db import transaction

    with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
        services.apply_invoice(invoice, payment=second)
    assert Notification.objects.filter(user=root_user, title__contains="paid twice").exists()
