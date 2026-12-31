(function (root) {
  "use strict";

  var formatterCache = new Map();

  function formatter(zone) {
    if (!formatterCache.has(zone)) {
      formatterCache.set(zone, new Intl.DateTimeFormat("en-US-u-ca-gregory-nu-latn", {
        timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"
      }));
    }
    return formatterCache.get(zone);
  }

  function wallAt(epoch, zone) {
    var parts = {};
    formatter(zone).formatToParts(new Date(epoch)).forEach(function (part) {
      if (part.type !== "literal") { parts[part.type] = Number(part.value); }
    });
    return {year: parts.year, month: parts.month, day: parts.day,
      hour: parts.hour, minute: parts.minute, second: parts.second};
  }

  function wallStamp(parts) {
    return Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second);
  }

  function sameWall(left, right) {
    return left.year === right.year && left.month === right.month && left.day === right.day &&
      left.hour === right.hour && left.minute === right.minute && left.second === right.second;
  }

  function offsetAt(epoch, zone) {
    var wholeSecond = Math.floor(epoch / 1000) * 1000;
    return wallStamp(wallAt(wholeSecond, zone)) - wholeSecond;
  }

  // TIME-6 (issue #482): the page carries the agency zone's offsets under the server's rules
  // (shell/zone_rules.py). If this browser's rules give any other offset at one of those
  // instants, its rules are out of step: it converts no time either way, and says so once.
  var OUT_OF_STEP_ENTRY = "This browser's time-zone rules are out of date. Update the browser or use another device.";
  var stepChecks = {}, stepWarned = false;

  function serverRules() {
    if (typeof document === "undefined" || !document.getElementById) { return null; }
    var node = document.getElementById("cya-zone-rules");
    if (!node) { return null; }
    try { return JSON.parse(node.textContent); } catch (_error) { return null; }
  }

  function rulesInStep(zone) {
    if (!Object.prototype.hasOwnProperty.call(stepChecks, zone)) {
      var rules = serverRules(), inStep = true;
      if (rules && rules.zone === zone && Array.isArray(rules.offsets)) {
        try {
          inStep = rules.offsets.every(function (pair) { return offsetAt(pair[0], zone) === pair[1] * 1000; });
        } catch (_error) {
          // An unknown zone is reported by the callers' own checks.
          inStep = true;
        }
      }
      stepChecks[zone] = inStep;
      if (!inStep && !stepWarned && root.console && typeof root.console.warn === "function") {
        stepWarned = true;
        root.console.warn("This browser's time-zone rules for " + zone +
          " differ from the server's; times are not converted in this page.");
      }
    }
    return stepChecks[zone];
  }

  function outOfStep(message) {
    var error = new Error(message);
    error.outOfStep = true;
    return error;
  }

  function parseWall(text) {
    var match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/.exec(text);
    if (!match) { throw new Error("Choose a valid agency-local date and time."); }
    var parts = {year: Number(match[1]), month: Number(match[2]), day: Number(match[3]),
      hour: Number(match[4]), minute: Number(match[5]), second: 0};
    var date = new Date(wallStamp(parts));
    if (!sameWall(wallAt(date.getTime(), "UTC"), parts)) {
      throw new Error("Choose a valid agency-local date and time.");
    }
    return parts;
  }

  function transitionAfterGap(localStamp, zone, start, end, beforeOffset, afterOffset) {
    if (afterOffset <= beforeOffset) { return null; }
    var low = start, high = end;
    while (high - low > 1000) {
      var middle = low + Math.floor((high - low) / 2);
      if (offsetAt(middle, zone) === beforeOffset) { low = middle; }
      else { high = middle; }
    }
    var gapStart = high + beforeOffset;
    var gapEnd = high + afterOffset;
    return localStamp >= gapStart && localStamp < gapEnd ? high : null;
  }

  function toUtc(text, zone) {
    if (typeof zone !== "string" || !zone.trim()) {
      throw new Error("The agency time zone is unavailable. Contact an administrator.");
    }
    try {
      formatter(zone).format(0);
    } catch (_error) {
      throw new Error("The agency time zone is unavailable. Contact an administrator.");
    }
    if (!rulesInStep(zone)) { throw outOfStep(OUT_OF_STEP_ENTRY); }
    var requested = parseWall(text), localStamp = wallStamp(requested);
    // Collect offsets around the entered wall time. Exact round trips identify normal and
    // repeated wall times; sorting chooses the first occurrence, as TIME-3 requires.
    var radius = 48 * 60 * 60 * 1000, step = 30 * 60 * 1000;
    var start = localStamp - radius, end = localStamp + radius;
    var offsets = new Set(), transitions = [], previousAt = start;
    var previousOffset = offsetAt(previousAt, zone);
    offsets.add(previousOffset);
    for (var at = start + step; at <= end; at += step) {
      var currentOffset = offsetAt(at, zone);
      offsets.add(currentOffset);
      if (currentOffset !== previousOffset) {
        transitions.push({start: previousAt, end: at, before: previousOffset, after: currentOffset});
      }
      previousAt = at;
      previousOffset = currentOffset;
    }

    var candidates = [];
    offsets.forEach(function (offset) {
      var candidate = localStamp - offset;
      if (sameWall(wallAt(candidate, zone), requested)) { candidates.push(candidate); }
    });
    if (candidates.length) { return new Date(Math.min.apply(Math, candidates)).toISOString(); }

    // TIME-3 maps a nonexistent wall time to the exact first valid instant after its gap.
    for (var index = 0; index < transitions.length; index += 1) {
      var transition = transitions[index];
      var gap = transitionAfterGap(localStamp, zone, transition.start, transition.end,
        transition.before, transition.after);
      if (gap !== null) { return new Date(gap).toISOString(); }
    }
    throw new Error("That agency-local time could not be resolved. Check the date and time zone.");
  }

  function offsetMinutes(stamp, zone) {
    var name = "";
    new Intl.DateTimeFormat("en-US", {timeZone: zone, timeZoneName: "longOffset"})
      .formatToParts(new Date(stamp)).forEach(function (part) {
        if (part.type === "timeZoneName") { name = part.value; }
      });
    var match = /GMT([+-])(\d{2}):(\d{2})/.exec(name);
    return match ? (match[1] === "-" ? -1 : 1) * (Number(match[2]) * 60 + Number(match[3])) : 0;
  }

  function wallText(stamp, zone) {
    return new Intl.DateTimeFormat("en-CA-u-ca-gregory-nu-latn", {
      timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23"
    }).format(new Date(stamp));
  }

  // The calendar day, YYYY-MM-DD, of an instant in the agency's zone (SPEC EXD-4).
  function localDate(iso, zone) {
    var problem = rulesInStep(zone) ? null : outOfStep("The browser's time zone rules are out of date.");
    if (problem) { throw problem; }
    return wallText(iso, zone).slice(0, 10);
  }

  // True when the wall time at this instant also occurs at another instant: a fall-back
  // transition repeats a span as long as its offset change. The other occurrence lies that change
  // away, so each difference between the offsets here and two days either side is tried in both
  // directions and confirmed by comparing wall times. Two days covers every backward shift in the
  // time zone database (the longest is about a day, e.g. Pacific/Kwajalein in 1969; review of
  // PR #241), and the comparison means a sampled offset can never invent a repeat.
  function repeatedWallTime(stamp, zone) {
    var day = 86400000, wall = wallText(stamp, zone);
    var offsets = [offsetMinutes(stamp - 2 * day, zone), offsetMinutes(stamp, zone), offsetMinutes(stamp + 2 * day, zone)];
    for (var i = 0; i < offsets.length; i += 1) {
      for (var j = i + 1; j < offsets.length; j += 1) {
        var shift = Math.abs(offsets[i] - offsets[j]) * 60000;
        if (shift && (wallText(stamp + shift, zone) === wall || wallText(stamp - shift, zone) === wall)) { return true; }
      }
    }
    return false;
  }

  // The zone name as the server writes it (Python's %Z): "EDT" stays; a numeric name such as
  // "GMT+11" or "GMT+10:30" becomes "+11" or "+1030", so browser and server text agree.
  function zoneName(name) {
    var match = /^GMT([+-])(\d{1,2})(?::(\d{2}))?$/.exec(name || "");
    if (!match) { return name; }
    var hours = ("0" + match[2]).slice(-2), minutes = match[3] && match[3] !== "00" ? match[3] : "";
    return match[1] + hours + minutes;
  }

  function formatUtc(iso, zone, precision) {
    var date = new Date(iso);
    if (isNaN(date.getTime())) { return ""; }
    if (typeof zone !== "string" || !zone.trim()) {
      throw new Error("The agency time zone is unavailable. Contact an administrator.");
    }
    if (!rulesInStep(zone)) { throw outOfStep("This browser's time-zone rules are out of date; the time can't be shown."); }
    try {
      var fields = {}, showSeconds = precision === "seconds";
      var formatOptions = {
        timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit",
        hour: "2-digit", minute: "2-digit", hourCycle: "h23",
        timeZoneName: "short"
      };
      if (showSeconds) { formatOptions.second = "2-digit"; }
      new Intl.DateTimeFormat("en-CA-u-ca-gregory-nu-latn", formatOptions).formatToParts(date).forEach(function (part) {
        if (part.type !== "literal") { fields[part.type] = part.value; }
      });
      // Station time without a zone (issue #235 C1), except in the repeated fall-back hour,
      // where the same wall time names two instants and the abbreviation tells them apart.
      return fields.year + "-" + fields.month + "-" + fields.day + " " +
        fields.hour + ":" + fields.minute + (showSeconds ? ":" + fields.second : "") +
        (repeatedWallTime(date.getTime(), zone) ? " " + zoneName(fields.timeZoneName) : "");
    } catch (_error) {
      throw new Error("The agency time zone is unavailable. Contact an administrator.");
    }
  }

  root.CyaTimezones = {formatUtc: formatUtc, toUtc: toUtc, localDate: localDate, rulesInStep: rulesInStep};
})(typeof window === "undefined" ? globalThis : window);
