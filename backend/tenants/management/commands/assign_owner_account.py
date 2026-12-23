from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from tenants.models import MajorAccount, OwnerAccount


class Command(BaseCommand):
    help = "Place existing major accounts (with none yet) under an owner account."

    def add_arguments(self, parser):
        parser.add_argument("owner_username")
        parser.add_argument(
            "major_account_ids", nargs="*", help="Omit and use --all instead."
        )
        parser.add_argument("--all", action="store_true")

    @transaction.atomic
    def handle(self, *args, **options):
        owner = OwnerAccount.objects.filter(
            user__username=options["owner_username"]
        ).first()
        if owner is None:
            raise CommandError("No owner account for that username.")

        ids = options["major_account_ids"]
        if bool(ids) == options["all"]:
            raise CommandError("Give account ids or --all, not both or neither.")

        accounts = MajorAccount.objects.filter(owner_account__isnull=True)
        if ids:
            accounts = accounts.filter(id__in=ids)

        count = accounts.update(owner_account=owner)
        self.stdout.write(
            self.style.SUCCESS(f"Assigned {count} major account(s) to {owner.name}.")
        )
