import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.models import Q

class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('wallets', '0003_alter_ledgertransaction_transaction_type'),
    ]
    operations = [
        migrations.RemoveConstraint(model_name='wallet', name='wallet_exactly_one_owner'),
        migrations.AddField(
            model_name='wallet', name='owner',
            field=models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='owner_wallet', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddConstraint(
            model_name='wallet',
            constraint=models.CheckConstraint(
                condition=(
                    Q(major_account__isnull=False, player_slot__isnull=True, platform_reserve=False, owner__isnull=True)
                    | Q(major_account__isnull=True, player_slot__isnull=False, platform_reserve=False, owner__isnull=True)
                    | Q(major_account__isnull=True, player_slot__isnull=True, platform_reserve=True, owner__isnull=True)
                    | Q(major_account__isnull=True, player_slot__isnull=True, platform_reserve=False, owner__isnull=False)
                ), name='wallet_exactly_one_owner'
            ),
        ),
        migrations.AlterField(
            model_name='ledgertransaction', name='transaction_type',
            field=models.CharField(max_length=20, choices=[
                ('ISSUANCE','Virtual credit issuance'),('ALLOCATION','Credit allocation'),
                ('RESERVATION','Reservation'),('RELEASE','Reservation release'),
                ('SETTLEMENT','Game settlement'),('ADJUSTMENT','Administrative adjustment'),
                ('OWNER_FUNDING','Platform to owner funding'),
                ('OWNER_ALLOCATION','Owner allocation to Major Account'),
                ('OWNER_TRANSFER','Owner transfer between Major Accounts'),
            ]),
        ),
        migrations.RunPython(
            lambda apps, schema_editor: [
                apps.get_model('wallets', 'Wallet').objects.get_or_create(owner_id=owner_id)
                for owner_id in apps.get_model('accounts', 'User').objects.filter(role='MAJOR_OWNER').values_list('id', flat=True)
            ], migrations.RunPython.noop,
        ),,

    ]
