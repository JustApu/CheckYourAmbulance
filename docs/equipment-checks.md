# Equipment checks: a guide

For administrators, supervisors and crew of an agency with **Equipment maintenance**
([SPEC](../SPEC.md) §11.12, [issue #845](https://github.com/JustApu/CheckYourAmbulance/issues/845)).
How it is built is in [Maintenance rules, due state and work](maintenance.md#equipment-checks-groups-and-policy).

An equipment check says what someone found on one asset at one moment: a cardiac monitor, a rescue
boat, a suction unit. It needs no other module. Two things look alike and are separate:

- **A maintenance rule** says when *service* is due. A check completes no rule, and work completes no
  check.
- **A vehicle's checklist** belongs to Vehicle checks. A Pass of "Monitor present" there says nothing
  about the monitor's own checklist, nor the other way round.

An ambulance, a truck or another motor vehicle is a vehicle and is checked in Vehicle checks. A boat,
or a trailer without an odometer, is equipment.

## Who may do what

An Administrator gives these groups to roles on the permissions page of the module.

| Group | What it allows | Who starts with it |
|---|---|---|
| *Check equipment* | See the assets, their checks and their problems. Check, correct one's own check, report a problem, record its repair and verify it. | Crew, Supply Officer, Vehicle Officer, Supervisor, Administrator |
| *Manage checks* | The same, and set up checklists, templates and schedules, put an asset in or out of service, and assign, suspend or schedule the work on a problem. | Supervisor, Administrator |

Only an Administrator can invalidate another person's check, or close a problem without a
verification while it still has an item to verify. Maintenance rules, work and costs stay with the
groups that they had: someone who only checks equipment does not see them.

## Set up

1. **Give the asset a checklist.** Open the asset and choose *Manage equipment checklist*. A
   checklist is one list of items in a set order. An item is one of four kinds:
   - a **condition**, which a person calls Passed or Failed;
   - a **count**, Failed unless it is the exact number;
   - a **measurement**, Failed outside its limits, or judged by the person when it has none;
   - an **expiration date**, Failed from the day after the date.
2. **Publish it.** The draft can be changed as often as needed. A published version cannot: a change
   is a new version, and earlier checks keep the version they were made with.
3. **Add a schedule, if it should be due.** *Check schedule* repeats every day, on chosen days of the
   week, or every so many days or months, with a due time and the time allowed before and after it.
   Without a schedule the asset can be checked at any time and is never due, overdue or missed.

For several like assets, use *Checklist templates*: one step gives each of them its own checklist,
which is changed on its own from then on. A checklist can also be copied from another asset's, without
its history.

Before a change that touches a check that is open now, the page shows what becomes of it, and asks for
a confirmation.

## Check

Open the asset, choose *Check this asset* and save each item on its own. Two people can check one asset
at the same time; whoever saves an item second is told of the first result and may save anyway. Both
stay in the history.

- **The due time is met item by item.** An asset with 4 of 5 items checked is not checked. Ending the
  check changes nothing about that.
- **Late and missed.** After the time allowed, an item is *Overdue* and can still be done late. When the
  next window opens it is *Missed*, and stays so.
- **A failed item opens a problem on the asset.** It changes neither the asset's service status nor
  that of the vehicle it is on. A later Pass does not close the problem: record the repair, then choose
  *Check the repair* on the problem's page. When each of its items has passed there, it is closed as
  verified. A Failed one sends it back to *In Progress*.
- **A result is never erased.** Its author can correct it, and an Administrator can invalidate it. Both
  stay visible with their reason.

## In and out of service

A user with *manage checks* marks an asset out of service and back, with a reason. Its due times in
between are *Exempt*, which is not Passed. It can still be checked, and its problems and maintenance
stay listed. For an asset in Inventory, Inventory keeps the status while the agency has that module.

A retired asset owes nothing and cannot be checked. Its history stays readable, and an open problem
stays open.

## See what needs someone

- **Home** lists each asset once for each due time, with the number of items left, and the dates that
  are expiring or expired.
- **Assets** shows the state of each asset and filters by it.
- **A daily email** tells those with *manage checks* what is overdue, and which dates are near or
  past. Everyone can turn it off for themselves.
- **Check reports** lists and exports checks, what was due, late or missed, checks by person, and
  problems, also as of an earlier moment.

Warning days for dates are set under *Administration → Expiration warnings*.

## When the module ends or comes back

Nothing is shown, owed or emailed while an agency does not have Equipment maintenance. Its records are
kept. After it subscribes again, nothing is owed for the time in between.
