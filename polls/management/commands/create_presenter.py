import secrets

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email


class Command(BaseCommand):
    help = "Create a presenter account (the e-mail is the login) with a random temporary password."

    def add_arguments(self, parser):
        parser.add_argument("email")
        parser.add_argument("name", nargs="+", help="Full name, e.g. Asha Rao")

    def handle(self, *args, email, name, **options):
        User = get_user_model()
        email = email.strip().lower()
        try:
            validate_email(email)
        except ValidationError:
            raise CommandError(f"'{email}' is not a valid email address.")
        if User.objects.filter(username__iexact=email).exists() or User.objects.filter(email__iexact=email).exists():
            raise CommandError(f"An account for {email} already exists.")
        full_name = " ".join(name).strip()
        first, _, last = full_name.partition(" ")
        password = secrets.token_urlsafe(9)  # 12 characters, random
        User.objects.create_user(
            username=email, email=email, password=password,
            first_name=first[:150], last_name=last[:150], is_staff=False, is_superuser=False,
        )
        self.stdout.write(self.style.SUCCESS(f"Created presenter account for {full_name}"))
        self.stdout.write(f"  Login (email): {email}")
        self.stdout.write(f"  Temporary password: {password}")
        self.stdout.write("Give these to the person and ask them to change the password after the first login.")
