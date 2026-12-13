"""The suggested categories of the in-app contact form (SPEC 15.7.0 TEN-16, issue #539).

A suggestion is a hint to the system administrator working the ticket. It is not the ticket's
classification and sets none (cya.routing.tickets classifies). The routing database keeps the
same keys (cya.routing.models.ContactTicket.SUGGESTIONS); a test keeps the two lists equal.
"""

SUGGESTED_CATEGORIES = (
    ("HELP", "Help using the app"),
    ("BROKEN", "Something is not working"),
    ("QUESTION", "Question"),
    ("FEATURE", "Feature request"),
    ("ACCESS", "Account or sign-in access"),
    ("PRIVACY", "Privacy or data request"),
    ("BILLING", "Billing or subscription"),
    ("OTHER", "Other"),
)
KEYS = frozenset(key for key, _label in SUGGESTED_CATEGORIES)
LABELS = dict(SUGGESTED_CATEGORIES)
