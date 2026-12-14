from django.core.management.base import BaseCommand, CommandError
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.accounts.models import User
from apps.core import audit


class Command(BaseCommand):
    help = "Remove a user's authenticator app (they set it up again at next login). For a lost phone."

    def add_arguments(self, parser):
        parser.add_argument("email")

    def handle(self, *args, **options):
        user = User.objects.filter(email__iexact=options["email"].strip()).first()
        if user is None:
            raise CommandError("No user with that email.")
        count, _ = TOTPDevice.objects.filter(user=user).delete()
        audit.log("user.2fa_reset_by_command", obj=user)
        self.stdout.write(self.style.SUCCESS(f"Removed {count} device(s) of {user.email}."))
