"""Paper checks that carry an expiration date (SPEC 7.10 EXD-4, EXD-6; issue #880)."""

from datetime import date, time

from cya.checks.commands import CheckError
from cya.checks.models import CheckRecord
from cya.paper.tests.support import PaperCheckCase
from cya.seals.dates_in_use import DateKey, dates_in_use


class PaperDateTests(PaperCheckCase):
    """The clock is on June 3; the paper checks were performed on June 2."""

    def own_items(self, vehicle=None):
        items = super().own_items(vehicle)
        items[0]["expiration_tracked"] = True
        return items

    def in_use(self):
        key = DateKey(str(self.vehicle.pk), str(self.suction.pk))
        return dates_in_use(str(self.org.pk), [key], at=self.clock.now).get(key)

    def test_the_date_is_judged_by_the_day_the_paper_check_was_made(self):
        batch = self.batch(at=time(6, 15))
        with self.assertRaises(CheckError):
            self.paper(batch, expiration_date="2026-06-01")
        row = CheckRecord.objects.get(
            pk=self.paper(batch, expiration_date="2026-06-02").body["check_id"]
        )
        self.assertEqual((row.outcome, row.observed_date), ("PASSED", date(2026, 6, 2)))
        found = self.in_use()
        self.assertEqual((found.expires_on, found.read_at), (date(2026, 6, 2), row.performed_at))

    def test_an_earlier_paper_check_does_not_replace_a_later_date(self):
        self.live(expiration_date="2026-12-31")
        self.paper(self.batch(), expiration_date="2026-07-31")
        self.assertEqual(self.in_use().expires_on, date(2026, 12, 31))

    def test_the_performers_read_the_date(self):
        batch = self.batch(actor=self.supervisor, performers=[self.supervisor, self.crew])
        self.paper(batch, actor=self.supervisor, expiration_date="2026-07-31")
        self.assertEqual(
            set(self.in_use().reader_ids), {str(self.supervisor.pk), str(self.crew.pk)}
        )
