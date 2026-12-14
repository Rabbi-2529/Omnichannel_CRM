import getpass

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import User
from apps.rbac.services import get_or_create_root_roles


class Command(BaseCommand):
    help = "Create a root user (platform owner) with the Super Admin role."

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True)
        parser.add_argument("--name", required=True, help="Full name")
        parser.add_argument("--password", help="Leave out to type it (safer: not kept in shell history)")
        parser.add_argument("--role", default="super_admin", choices=["super_admin", "support"])
        parser.add_argument(
            "--django-admin", action="store_true", help="Also allow /django-admin/ (developers only)"
        )

    def handle(self, *args, **options):
        email = User.objects.normalize_email(options["email"])
        if User.objects.filter(email__iexact=email).exists():
            raise CommandError(f"A user with email {email} already exists.")

        password = options["password"]
        if not password:
            password = getpass.getpass("Password: ")
            if password != getpass.getpass("Password (again): "):
                raise CommandError("The passwords do not match.")
        try:
            validate_password(password)
        except ValidationError as exc:
            raise CommandError(" ".join(exc.messages)) from exc

        role = get_or_create_root_roles()[options["role"]]
        user = User.objects.create_root_user(
            email,
            options["name"],
            password=password,
            role=role,
            is_staff=options["django_admin"],
            is_superuser=options["django_admin"],
        )
        self.stdout.write(self.style.SUCCESS(f"Root user {user.email} created with role {role.name}."))
