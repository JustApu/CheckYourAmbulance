"""The pages about one person or organization that receives property (issue #795).

Their directory record, what they have, what they should have and an open recovery are separate
pages with separate permissions (IAZ-2). Each of those pages offers the others through here, and
only those the viewer can open: a link to a page that would answer "not found" would confirm
property the viewer may not see (IAZ-5).
"""

from collections import namedtuple

from django.urls import reverse

from cya.inventory import assignment as assignments
from cya.inventory import recovery
from cya.inventory.access import effective_access

PersonLink = namedtuple("PersonLink", "label url")


def visible_assignments(user, access, recipient_id):
    """The open assignments to one recipient whose home location grants the viewer property."""
    rows = assignments.assignments_of(user, recipient_ids=[recipient_id]).order_by(
        "asset__asset_tag", "item__name", "id"
    )
    for row in rows:
        home = row.asset.home_location_id if row.asset_id is not None else row.home_location_id
        if access.allows("property", home):
            yield row


def holds_visible(user, access, recipient_id):
    """Whether the page of what they have opens for this viewer."""
    return next(visible_assignments(user, access, recipient_id), None) is not None


def person_links(user, access, recipient, current):
    """The other pages about ``recipient``; ``current`` is the route already open."""
    found = []

    def add(label, name, target):
        if name != current:
            found.append(PersonLink(label, reverse(name, args=[target])))

    if access.anywhere("property"):
        if current == "inventory-recipient-property" or holds_visible(user, access, recipient.pk):
            add("What they have", "inventory-recipient-property", recipient.pk)
        add("What they should have", "inventory-recipient-entitlements", recipient.pk)
        opened = recovery.open_recovery(user.organization_id, recipient.pk)
        if opened is not None and recovery.visible_lines(access, opened):
            add("Property recovery", "inventory-recovery", opened.pk)
    if effective_access(user=user, permission="directory").allowed:
        add("Directory record", "inventory-recipient", recipient.pk)
    return found
