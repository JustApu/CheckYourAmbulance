"""An equipment check schedule in words, for the setup pages (SPEC §11.12 EQC-8)."""

from cya.equipment_maintenance.schedule_values import schedule_of
from cya.maintenance.check_schedule import DAY, HOUR

MINUTE = 60
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def duration_text(seconds):
    """Whole days, hours or minutes in words; a schedule set here has no seconds."""
    if not seconds:
        return "no time"
    for unit, size in (("day", DAY), ("hour", HOUR), ("minute", MINUTE), ("second", 1)):
        if seconds % size == 0:
            amount = seconds // size
            return f"{amount} {unit}" + ("" if amount == 1 else "s")
    raise AssertionError("unreachable: every number of seconds divides by one")


def repetition_text(row):
    if row.repeat == "daily":
        return "Every day"
    if row.repeat == "days_of_week":
        *others, last = [DAY_NAMES[day] for day in schedule_of(row).repetition.weekdays]
        return f"Every {', '.join(others)} and {last}" if others else f"Every {last}"
    return f"Every {row.every} {row.repeat}" if row.every > 1 else f"Every {row.repeat[:-1]}"


def schedule_words(row):
    """What a set schedule says, for a page: a revision, or the columns of one."""
    return {
        "repetition": repetition_text(row),
        "first_date": row.first_date.isoformat(),
        "due_time": row.due_time.isoformat("minutes"),
        "window": duration_text(row.window_seconds),
        "grace": duration_text(row.grace_seconds),
    }


def schedule_text(row, *, first_date=True):
    """The same in one sentence; a template has no first date."""
    words = schedule_words(row)
    return (
        f"{words['repetition']} at {words['due_time']}, "
        + (f"first date {words['first_date']}, " if first_date else "")
        + f"on time from {words['window']} before to {words['grace']} after."
    )
