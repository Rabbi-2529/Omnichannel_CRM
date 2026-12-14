"""Data for the load test (loadtest/README.md). Run it on a test server or locally, never on the
live one: it makes a company "Load Test Ltd" with agents, contacts and a draft SMS campaign.

    python manage.py loadtest_seed --agents 200 --contacts 10000 --provider http://127.0.0.1:8790

It writes loadtest/seed.json (kept out of git): session cookies of the agents and the owner (no
passwords are needed or stored), the Telegram channel's webhook address and secret, and the
campaign to start. Run it again to start fresh: --reset removes the old load-test company first.

The channels point at --provider, the local stand-in for Telegram and the SMS API
(loadtest/provider_stub.py): a load test must never reach a real provider.
"""

import json
import random
from pathlib import Path

from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore as DbSessionStore
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils.module_loading import import_string

from apps.accounts.models import User
from apps.channels import services as channel_services
from apps.companies.models import FEATURES, Company, Plan
from apps.companies.services import OwnerData, create_company
from apps.crm.models import Contact
from apps.rbac.models import Role

SLUG = "load-test-ltd"
BACKEND = "apps.accounts.backends.EmailBackend"


def _session(user) -> str:
    """A logged-in session for `user`, made the same way login() makes one."""
    engine = import_string(f"{settings.SESSION_ENGINE}.SessionStore")
    store = engine() if engine is not DbSessionStore else DbSessionStore()
    store[SESSION_KEY] = str(user.pk)
    store[BACKEND_SESSION_KEY] = BACKEND
    store[HASH_SESSION_KEY] = user.get_session_auth_hash()
    store.set_expiry(settings.SESSION_COOKIE_AGE)
    store.save()
    return store.session_key


class Command(BaseCommand):
    help = "Make the data for a load test (never on the live server)."

    def add_arguments(self, parser):
        parser.add_argument("--agents", type=int, default=200)
        parser.add_argument("--contacts", type=int, default=10000)
        parser.add_argument(
            "--provider", default="http://127.0.0.1:8790", help="Stand-in for Telegram and SMS."
        )
        parser.add_argument("--base-url", default=settings.SITE_URL, help="Where Locust will reach the site.")
        parser.add_argument("--reset", action="store_true", help="Remove an earlier load-test company first.")
        parser.add_argument(
            "--remove", action="store_true", help="Only remove the load-test company and seed.json."
        )
        parser.add_argument(
            "--out", default="", help="Where to write seed.json (default loadtest/seed.json)."
        )
        parser.add_argument(
            "--i-know-this-is-not-live", action="store_true", help="Needed when DEBUG is off."
        )

    def handle(self, *args, **o):
        if not settings.DEBUG and not o["i_know_this_is_not_live"]:
            raise CommandError(
                "DEBUG is off: is this the live server? Add --i-know-this-is-not-live on a test server."
            )
        self.out = Path(o["out"]) if o["out"] else Path(settings.BASE_DIR) / "loadtest" / "seed.json"
        if o["remove"]:
            self._remove()
            return
        if settings.TELEGRAM_API_URL.startswith("https://api.telegram.org"):
            self.stderr.write(
                "Note: start the web server and worker with TELEGRAM_API_URL=" + o["provider"] + "/telegram "
                "so agent replies go to the stand-in, not to Telegram."
            )
        if Company.objects.filter(slug=SLUG).exists() and not o["reset"]:
            raise CommandError("Load Test Ltd exists already; add --reset to make it again.")
        self._remove()

        with transaction.atomic():
            plan, _ = Plan.objects.update_or_create(
                code="loadtest",
                defaults={
                    "name": "Load test",
                    "is_active": True,  # off again below: never offered to companies
                    "max_users": o["agents"] + 5,
                    "max_channels": 10,
                    "max_contacts": o["contacts"] + 10000,
                    "monthly_messages": 10_000_000,
                    "storage_mb": 100_000,
                    "features": dict.fromkeys(FEATURES, True),
                },
            )
            company = create_company(
                name="Load Test Ltd",
                slug=SLUG,
                email="owner@loadtest.test",
                phone="+8801700000000",
                plan=plan,
                status=Company.Status.ACTIVE,
                owner=OwnerData(full_name="Load Owner", email="owner@loadtest.test", password=None),
                send_welcome=False,
            )
            Plan.objects.filter(pk=plan.pk).update(is_active=False)
            owner = company.users.get(is_owner=True)
            User.objects.filter(pk=owner.pk).update(must_change_password=False, status=User.Status.ACTIVE)
            owner.refresh_from_db()
            agent_role = Role.objects.get(company=company, key="agent")
            agents = [
                User.objects.create_company_user(
                    company,
                    f"agent{n:03d}@loadtest.test",
                    f"Agent {n:03d}",
                    agent_role,
                    password=None,
                    status=User.Status.ACTIVE,
                    availability="online",
                    max_open_chats=50,
                )
                for n in range(1, o["agents"] + 1)
            ]
            telegram = channel_services.create_channel(
                company,
                channel_type="telegram",
                name="Load bot",
                credentials={"bot_token": "123456:LOADTEST"},
                settings={},
                external_id="900001",
                by=owner,
            )
            sms = channel_services.create_channel(
                company,
                channel_type="sms",
                name="Load SMS",
                credentials={
                    "api_url": o["provider"] + "/sms",
                    "api_key": "loadtest",
                    "sender_id": "LOADTEST",
                },
                settings={},
                by=owner,
            )
            rng = random.Random(12)  # noqa: S311 - made-up test numbers, repeatable
            numbers = rng.sample(range(10_000_000, 99_999_999), o["contacts"])
            Contact.objects.bulk_create(
                [
                    Contact(
                        company=company, full_name=f"Customer {i:05d}", mobile=f"+88017{n}", source="import"
                    )
                    for i, n in enumerate(numbers, 1)
                ],
                batch_size=2000,
            )
            from apps.campaigns.models import Campaign

            campaign = Campaign.objects.create(
                company=company,
                name="Load test campaign",
                channel_account=sms,
                audience="all",
                body="Hello {first_name}, this is the load test.",
                rate_per_minute=1000,
                created_by=owner,
            )

        seed = {
            "base_url": o["base_url"].rstrip("/"),
            "owner": _session(owner),
            "agents": [_session(a) for a in agents],
            "telegram": {
                "url": f"/webhooks/telegram/{telegram.public_id}/",
                "secret": telegram.webhook_secret,
            },
            "campaign": str(campaign.public_id),
            "session_cookie": settings.SESSION_COOKIE_NAME,
            "csrf_cookie": settings.CSRF_COOKIE_NAME,
        }
        target = self.out
        target.write_text(json.dumps(seed, indent=1), encoding="utf-8")
        self.stdout.write(
            self.style.SUCCESS(
                f"Load Test Ltd: {len(agents)} agents, {o['contacts']} contacts, "
                f"campaign {campaign.public_id}. "
                f"Wrote {target}."
            )
        )

    def _remove(self):
        from apps.companies.services import remove_company_files

        company = Company.objects.filter(slug=SLUG).first()
        if company is not None:
            pk = company.pk
            company.delete()
            remove_company_files(pk, [])
            self.stdout.write("Removed Load Test Ltd.")
        Plan.objects.filter(code="loadtest", companies__isnull=True).delete()
        self.out.unlink(missing_ok=True)
