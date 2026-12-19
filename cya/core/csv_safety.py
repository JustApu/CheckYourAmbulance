"""Spreadsheet formula neutralization for CSV files (kit library, Inventory imports and exports).

A cell that a spreadsheet would read as a formula gets one leading apostrophe on the way out,
and the import removes exactly that one apostrophe on the way in.
"""

FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def neutralize(value):
    # A value that already starts with an apostrophe is marked too, so a literal "'=x" survives
    # the round trip (review of PR #144): import removes exactly one apostrophe.
    return "'" + value if value.startswith((*FORMULA_STARTS, "'")) else value


def unneutralize(value):
    """Remove the one apostrophe `neutralize` adds; a value it did not mark is left as is."""
    if value.startswith("'") and value[1:].startswith((*FORMULA_STARTS, "'")):
        return value[1:]
    return value
