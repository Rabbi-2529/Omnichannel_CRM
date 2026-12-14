"""Demo data for development: plans, a root user, and a company with owner, manager and agent.

    python manage.py seed_demo

All demo users get the password in DEMO_PASSWORD (.env). Refuses to run when DEBUG is off.
"""

from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.accounts.models import User
from apps.companies.models import Company, Plan
from apps.companies.services import OwnerData, create_company
from apps.rbac.models import Role, Team
from apps.rbac.services import get_or_create_root_roles

_BASIC_CHANNELS = {"website_chat": True, "email": True}
_MORE_CHANNELS = {**_BASIC_CHANNELS, "sms": True, "messenger": True, "telegram": True}
_ALL_CHANNELS = {**_MORE_CHANNELS, "whatsapp": True, "instagram": True}

PLANS = [
    # code, name, monthly price (BDT), users, channels, contacts, messages, storage MB, features
    ("starter", "Starter", "1500", 3, 2, 1000, 5000, 1024, _BASIC_CHANNELS),
    (
        "growth",
        "Growth",
        "4500",
        10,
        5,
        10000,
        30000,
        5120,
        {**_MORE_CHANNELS, "sales": True, "helpdesk": True, "campaigns": True, "automation": True},
    ),
    (
        "business",
        "Business",
        "9500",
        30,
        12,
        100000,
        150000,
        20480,
        {
            **_ALL_CHANNELS,
            "sales": True,
            "helpdesk": True,
            "campaigns": True,
            "automation": True,
            "api": True,
        },
    ),
]

DEMO_ROOT = ("root@demo.test", "Platform Root")
DEMO_COMPANY = "Demo Trading Ltd"
DEMO_USERS = [
    # email, name, role key
    ("manager@demo.test", "Nusrat Manager", "manager"),
    ("agent@demo.test", "Rahim Agent", "agent"),
    ("agent2@demo.test", "Karim Agent", "agent"),
]


class Command(BaseCommand):
    help = "Create demo plans, a root user and a demo company with users (development only)."

    def add_arguments(self, parser):
        parser.add_argument("--force", action="store_true", help="Run even when DEBUG is off")

    def handle(self, *args, **options):
        if not settings.DEBUG and not options["force"]:
            raise CommandError("seed_demo is for development. Use --force to run it anyway.")
        password = getattr(settings, "DEMO_PASSWORD", "") or _env_demo_password()
        if not password:
            raise CommandError("Set DEMO_PASSWORD in .env first.")

        with transaction.atomic():
            plans = self._plans()
            self._root(password)
            self._company(plans["growth"], password)
        self.stdout.write(
            self.style.SUCCESS(
                "Demo data is ready. Users: see DEMO_* in seed_demo.py; password = DEMO_PASSWORD."
            )
        )

    def _plans(self) -> dict:
        plans = {}
        for order, (code, name, price, users, channels, contacts, messages, storage, features) in enumerate(
            PLANS
        ):
            plan, _ = Plan.objects.update_or_create(
                code=code,
                defaults={
                    "name": name,
                    "price_monthly": Decimal(price),
                    "price_yearly": Decimal(price) * 10,
                    "max_users": users,
                    "max_channels": channels,
                    "max_contacts": contacts,
                    "monthly_messages": messages,
                    "storage_mb": storage,
                    "features": features,
                    "sort_order": order,
                },
            )
            plans[code] = plan
        self.stdout.write(f"Plans: {', '.join(plans)}")
        return plans

    def _root(self, password):
        email, name = DEMO_ROOT
        if User.objects.filter(email=email).exists():
            self.stdout.write(f"Root user {email} exists")
            return
        role = get_or_create_root_roles()["super_admin"]
        User.objects.create_root_user(
            email, name, password=password, role=role, is_staff=True, is_superuser=True
        )
        self.stdout.write(f"Root user {email} created")

    def _company(self, plan, password):
        company = Company.objects.filter(slug="demo").first()
        if company is None:
            company = create_company(
                name=DEMO_COMPANY,
                slug="demo",
                email="info@demo.test",
                phone="+8801700000000",
                plan=plan,
                status=Company.Status.ACTIVE,
                owner=OwnerData(full_name="Fatema Owner", email="owner@demo.test", password=password),
                business_type="Retail",
                address="Dhaka, Bangladesh",
                send_welcome=False,
            )
            User.objects.filter(email="owner@demo.test").update(must_change_password=False)
            self.stdout.write(f"Company {company.name} created with owner owner@demo.test")
        else:
            self.stdout.write(f"Company {company.name} exists")

        support = Team.objects.for_company(company).get(name="Support")
        for email, name, role_key in DEMO_USERS:
            if User.objects.filter(email=email).exists():
                continue
            role = Role.objects.get(company=company, key=role_key)
            user = User.objects.create_company_user(company, email, name, role, password=password)
            support.members.add(user)
            self.stdout.write(f"  {role.name}: {email}")
        self._sales_and_helpdesk(company)

    def _sales_and_helpdesk(self, company):
        """A few deals, tickets, a rule and a (switched off) menu bot, once (Phases 7-8)."""
        from apps.automation.models import AutomationRule, MenuBot
        from apps.crm.models import Contact
        from apps.sales import services as sales
        from apps.sales.models import Deal
        from apps.tickets import services as tickets
        from apps.tickets.models import Ticket, TicketCategory

        owner = company.users.get(is_owner=True)
        agent = User.objects.filter(email="agent@demo.test").first() or owner
        people = [
            ("Rahim Traders", "+8801711000101"),
            ("Karim Fashion House", "+8801711000102"),
            ("Nadia Electronics", "+8801711000103"),
        ]
        contacts = []
        for name, mobile in people:
            contact, _created = Contact.objects.get_or_create(
                company=company, full_name=name, defaults={"mobile": mobile, "lifecycle_stage": "prospect"}
            )
            contacts.append(contact)
        if not Deal.objects.for_company(company).exists():
            pipeline = sales.default_pipeline(company)
            stages = {s.name: s for s in pipeline.stages.all()}
            for title, value, stage, contact, person in (
                ("500 office chairs", 750000, "Proposal sent", contacts[0], agent),
                ("Eid uniforms", 320000, "Negotiation", contacts[1], agent),
                ("Showroom TVs", 1250000, "Qualified", contacts[2], owner),
                ("Spare parts", 45000, "New", contacts[0], owner),
            ):
                sales.create_deal(
                    company,
                    data={
                        "title": title,
                        "value": value,
                        "stage": stages[stage],
                        "contact": contact,
                        "owner": person,
                    },
                    by=owner,
                )
            self.stdout.write("  Demo deals added")
        if not Ticket.objects.for_company(company).exists():
            tickets.default_policy(company)
            billing, _ = TicketCategory.objects.get_or_create(company=company, name="Billing")
            TicketCategory.objects.get_or_create(company=company, name="Delivery")
            tickets.create_ticket(
                company,
                data={
                    "subject": "Invoice shows the wrong amount",
                    "contact": contacts[1],
                    "category": billing,
                    "priority": "high",
                    "assigned_to": agent,
                },
                by=owner,
            )
            tickets.create_ticket(
                company,
                data={"subject": "Chairs arrived late", "contact": contacts[0], "priority": "normal"},
                by=owner,
            )
            self.stdout.write("  Demo tickets added")
        if not AutomationRule.objects.for_company(company).exists():
            AutomationRule.objects.create(
                company=company,
                name="Price questions get a quick answer",
                trigger=AutomationRule.Trigger.MESSAGE_RECEIVED,
                conditions=[{"field": "message_text", "op": "any_word", "value": "price, dam, koto"}],
                actions=[
                    {
                        "type": "reply",
                        "text": "Thanks {first_name}! Our sales team will send the price shortly.",
                    }
                ],
                created_by=owner,
            )
            MenuBot.objects.get_or_create(
                company=company,
                defaults={
                    "is_active": False,
                    "greeting": "Welcome to Demo Trading! What do you need?",
                    "options": [
                        {"key": "1", "label": "Sales", "team": ""},
                        {"key": "2", "label": "Support", "team": ""},
                    ],
                    "after_choice": "Thanks! Our {option} team will reply soon.",
                },
            )
            self.stdout.write("  Demo rule and menu bot added")


def _env_demo_password() -> str:
    from config.env import env

    return env("DEMO_PASSWORD", default="")
