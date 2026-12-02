"""Unbound accounts: an account created before its first sign-in (SPEC 9.0.0 TEN-5, §3.6; #364).

An account may be created with no identity: issuer and subject both NULL. It cannot sign in,
because sign-in matches on issuer and subject. Binding sets both at once, exactly once (#365 does
it at the first verified sign-in). After that the identity is immutable, as before:
- the check allows both NULL or both non-blank, never one without the other;
- the trigger allows only the NULL-to-set change; clearing, changing or rebinding is refused.

Reversing refuses while any unbound account exists, since the old schema cannot hold one.
"""

from django.db import migrations, models

OLD_CHECK = (
    "ALTER TABLE `user` ADD CONSTRAINT user_identity_nonempty CHECK "
    "(CHAR_LENGTH(TRIM(idp_issuer)) > 0 AND CHAR_LENGTH(TRIM(idp_subject)) > 0)"
)
NEW_CHECK = (
    "ALTER TABLE `user` ADD CONSTRAINT user_identity_nonempty CHECK "
    "((idp_issuer IS NULL AND idp_subject IS NULL) OR "
    "(CHAR_LENGTH(TRIM(idp_issuer)) > 0 AND CHAR_LENGTH(TRIM(idp_subject)) > 0))"
)
DROP_CHECK = "ALTER TABLE `user` DROP CONSTRAINT user_identity_nonempty"

OLD_TRIGGER = """
CREATE TRIGGER user_identity_immutable BEFORE UPDATE ON `user` FOR EACH ROW
IF NOT (BINARY OLD.id <=> BINARY NEW.id)
   OR NOT (BINARY OLD.organization_id <=> BINARY NEW.organization_id)
   OR NOT (BINARY OLD.idp_issuer <=> BINARY NEW.idp_issuer)
   OR NOT (BINARY OLD.idp_subject <=> BINARY NEW.idp_subject) THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Identity anchors are immutable';
END IF
"""
NEW_TRIGGER = """
CREATE TRIGGER user_identity_immutable BEFORE UPDATE ON `user` FOR EACH ROW
IF NOT (BINARY OLD.id <=> BINARY NEW.id)
   OR NOT (BINARY OLD.organization_id <=> BINARY NEW.organization_id)
   OR (NOT (OLD.idp_issuer IS NULL AND OLD.idp_subject IS NULL)
       AND (NOT (BINARY OLD.idp_issuer <=> BINARY NEW.idp_issuer)
            OR NOT (BINARY OLD.idp_subject <=> BINARY NEW.idp_subject))) THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Identity anchors are immutable';
END IF
"""
DROP_TRIGGER = "DROP TRIGGER user_identity_immutable"


def refuse_reverse_with_unbound_accounts(apps, schema_editor):
    User = apps.get_model("cya_accounts", "User")
    if User.objects.filter(idp_subject__isnull=True).exists():
        raise RuntimeError("unbound accounts exist; the previous schema cannot hold them")


class Migration(migrations.Migration):
    dependencies = [("cya_accounts", "0002_identity_guards")]

    operations = [
        migrations.RunSQL([DROP_CHECK], reverse_sql=[OLD_CHECK]),
        migrations.RunSQL([DROP_TRIGGER], reverse_sql=[OLD_TRIGGER]),
        migrations.AlterField(
            model_name="user",
            name="idp_issuer",
            field=models.CharField(db_collation="utf8mb4_bin", max_length=255, null=True),
        ),
        migrations.AlterField(
            model_name="user",
            name="idp_subject",
            field=models.CharField(db_collation="utf8mb4_bin", max_length=255, null=True),
        ),
        migrations.RunSQL([NEW_CHECK], reverse_sql=[DROP_CHECK]),
        migrations.RunSQL([NEW_TRIGGER], reverse_sql=[DROP_TRIGGER]),
        # Last, so that on reverse it runs first, before anything is undone.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_unbound_accounts),
    ]
