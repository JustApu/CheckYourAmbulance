"""Unbound accounts and the bind-once identity guard (accounts migration 0003; issue #364)."""

from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import TestCase

from cya.accounts.models import Organization, User

ISSUER = "https://accounts.google.com"


class UnboundAccountTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Synthetic org", station_zone="UTC")

    def unbound(self, email="admin@example.test"):
        return User.objects.create(organization=self.org, email=email, display_name="")

    def update(self, user, **values):
        with transaction.atomic():
            User.objects.filter(pk=user.pk).update(**values)

    def test_an_unbound_account_has_no_identity(self):
        user = self.unbound()
        user.refresh_from_db()
        self.assertIsNone(user.idp_issuer)
        self.assertIsNone(user.idp_subject)

    def test_half_or_blank_identities_are_refused(self):
        for issuer, subject in [(ISSUER, None), (None, "sub-1"), ("", ""), (" ", "sub-1")]:
            with self.subTest(issuer=issuer, subject=subject):
                with self.assertRaises((IntegrityError, DatabaseError)), transaction.atomic():
                    User.objects.create(
                        organization=self.org,
                        idp_issuer=issuer,
                        idp_subject=subject,
                        email="x@example.test",
                    )

    def test_binding_sets_both_once_and_then_the_identity_is_immutable(self):
        user = self.unbound()
        self.update(user, idp_issuer=ISSUER, idp_subject="sub-1")
        user.refresh_from_db()
        self.assertEqual((user.idp_issuer, user.idp_subject), (ISSUER, "sub-1"))
        for values in [
            {"idp_subject": "sub-2"},
            {"idp_issuer": "https://other.example"},
            {"idp_issuer": None, "idp_subject": None},
            {"idp_subject": "SUB-1"},
        ]:
            with self.subTest(values=values), self.assertRaises(DatabaseError) as caught:
                self.update(user, **values)
            self.assertEqual(caught.exception.args[0], 1644)

    def test_a_half_bind_is_refused(self):
        user = self.unbound()
        with self.assertRaises((IntegrityError, DatabaseError)):
            self.update(user, idp_subject="sub-1")
        user.refresh_from_db()
        self.assertIsNone(user.idp_subject)

    def test_other_attributes_of_an_unbound_account_may_change(self):
        user = self.unbound()
        self.update(user, display_name="Synthetic Admin", email="new@example.test")
        user.refresh_from_db()
        self.assertEqual(user.display_name, "Synthetic Admin")
        self.assertIsNone(user.idp_subject)

    def test_the_identity_columns_keep_their_binary_collation(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT COLUMN_NAME, COLLATION_NAME, IS_NULLABLE FROM information_schema.COLUMNS "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'user' "
                "AND COLUMN_NAME IN ('idp_issuer', 'idp_subject') ORDER BY COLUMN_NAME"
            )
            rows = cursor.fetchall()
        self.assertEqual(
            list(rows),
            [("idp_issuer", "utf8mb4_bin", "YES"), ("idp_subject", "utf8mb4_bin", "YES")],
        )

    def test_several_unbound_accounts_may_exist(self):
        self.unbound("a@example.test")
        self.unbound("b@example.test")
        self.assertEqual(User.objects.filter(idp_subject__isnull=True).count(), 2)
