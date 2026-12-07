"""Name an agency user as the actor of a routing audit event (TEN-14, issue #335 part B).

An offboarding agency's Administrator acts read-only; a refused request or effect is recorded in
the routing audit log as a denied action of that Administrator, named by their id in the agency's
database. The two actor constraints are replaced to admit AGENCY_USER, which, like SYSTEM_ADMIN,
always carries an id.
"""

from django.db import migrations, models


def refuse_reverse_with_rows(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT COUNT(*) FROM `routing_audit_event` WHERE actor_kind = 'AGENCY_USER'"
        )
        if cursor.fetchone()[0]:
            raise RuntimeError("cannot reverse while agency-user audit events exist")


class Migration(migrations.Migration):
    dependencies = [
        ("cya_routing", "0015_agency_offboarding"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="routingauditevent",
            name="routing_audit_actor_kind",
        ),
        migrations.RemoveConstraint(
            model_name="routingauditevent",
            name="routing_audit_actor_id",
        ),
        migrations.AlterField(
            model_name="routingauditevent",
            name="actor_kind",
            field=models.CharField(
                choices=[
                    ("SYSTEM_ADMIN", "System administrator"),
                    ("OPERATOR", "Operator command"),
                    ("ANONYMOUS", "Anonymous"),
                    ("AGENCY_USER", "Agency user"),
                ],
                max_length=12,
            ),
        ),
        migrations.AddConstraint(
            model_name="routingauditevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    actor_kind__in=["SYSTEM_ADMIN", "OPERATOR", "ANONYMOUS", "AGENCY_USER"]
                ),
                name="routing_audit_actor_kind",
            ),
        ),
        migrations.AddConstraint(
            model_name="routingauditevent",
            constraint=models.CheckConstraint(
                condition=(
                    models.Q(actor_kind__in=["SYSTEM_ADMIN", "AGENCY_USER"], actor_id__isnull=False)
                    | (
                        ~models.Q(actor_kind__in=["SYSTEM_ADMIN", "AGENCY_USER"])
                        & models.Q(actor_id__isnull=True)
                    )
                ),
                name="routing_audit_actor_id",
            ),
        ),
        # Last, so that on reverse it runs first and refuses before anything is undone.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
