"""Agency auto-enrollment setting (SPEC 9.0.0 TEN-6, AUTH-6; issue #365).

One boolean on the agency's organization row, off for every existing and new agency until its
administrators turn it on. db_default keeps raw inserts that omit the column valid. Reversing drops
the column and its check.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0003_unbound_accounts"),
    ]

    operations = [
        migrations.AddField(
            model_name="organization",
            name="auto_enroll",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.AddConstraint(
            model_name="organization",
            constraint=models.CheckConstraint(
                condition=models.Q(("auto_enroll__in", [True, False])), name="org_auto_enroll_bool"
            ),
        ),
    ]
