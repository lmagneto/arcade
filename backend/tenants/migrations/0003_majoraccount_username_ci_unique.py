from django.db import migrations, models
from django.db.models.functions import Lower


class Migration(migrations.Migration):
    dependencies = [
        ("tenants", "0002_majoraccountcredential"),
    ]

    operations = [
        migrations.AddConstraint(
            model_name="majoraccountcredential",
            constraint=models.UniqueConstraint(
                Lower("username"),
                name="major_account_username_ci_unique",
            ),
        ),
    ]
