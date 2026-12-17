"""Owners of stored files other than deficiency photos (SPEC PHO-10, §17.10).

The archive job serializes each upload with the removal and purge of the file by locking the
record that owns it. A deficiency photo is locked through its deficiency's lock row. Another app
whose records own stored files, such as property incidents in ``cya.inventory``, registers a
locker here from its ``AppConfig.ready``, so this app need not import it.

A locker is called as ``locker(organization_id, stored_file_id)`` inside the job's transaction.
It returns True after taking a row lock on the owning record, or False when the file is not one
of its own.

Such an app also registers its server-copy retention job, which the deficiency photo retention
command runs after its own (FS-4): ``job(organization_id, *, limit)`` returns a report with
``removed``, ``already``, ``skipped`` and ``errors`` counts.

Its server-copy restore job, which the deficiency photo restore command runs after its own
(FS-8), is ``job(organization_id, *, limit)`` returning a report with ``restored``,
``already``, ``skipped`` and ``errors`` counts.
"""

_LOCKERS = []
_RETENTION_JOBS = []
_RESTORE_JOBS = []


def register(locker):
    """Register a locker once; a repeated registration is ignored."""
    if locker not in _LOCKERS:
        _LOCKERS.append(locker)


def lock_registered_owner(organization_id, stored_file_id):
    """Lock the owner of a stored file that is not a deficiency photo, if any app owns it."""
    return any(locker(organization_id, stored_file_id) for locker in _LOCKERS)


def register_retention(job):
    """Register a retention job once; a repeated registration is ignored."""
    if job not in _RETENTION_JOBS:
        _RETENTION_JOBS.append(job)


def registered_retention_jobs():
    return tuple(_RETENTION_JOBS)


def register_restore(job):
    """Register a restore job once; a repeated registration is ignored."""
    if job not in _RESTORE_JOBS:
        _RESTORE_JOBS.append(job)


def registered_restore_jobs():
    return tuple(_RESTORE_JOBS)
