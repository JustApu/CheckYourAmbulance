(function (root) {
  "use strict";
  // Reading an expiration date and judging a measured value in the browser (SPEC MSL-1, MSL-2,
  // EXD-2, issue #880). Only a help for the person: it says early what the server will decide, so
  // a Failed check can ask for its problem report first. The server judges every check itself.
  // Shared by the checklist and the seal page. Decimal text is compared exactly, never as floats.
  var NUMBER = /^-?[0-9]{1,19}(\.[0-9]{1,10})?$/, PLACES = 10;

  function scaled(text) {
    var negative = text.charAt(0) === "-", parts = text.replace("-", "").split(".");
    var digits = parts[0] + ((parts[1] || "") + "0000000000").slice(0, PLACES);
    var number = BigInt(digits);
    return negative ? -number : number;
  }
  function isNumber(text) { return NUMBER.test(text); }
  function accepts(rules, text) {
    if (!rules) { return true; }
    var number = scaled(text);
    if (rules.step) { return number % scaled(rules.step) === BigInt(0); }
    if (rules.choices) { return rules.choices.some(function (c) { return scaled(c.value) === number; }); }
    return true;
  }
  function hasLimits(rules) { return !!(rules && (rules.lowest || rules.highest)); }
  function within(rules, text) {
    if (!hasLimits(rules)) { return true; }
    var number = scaled(text), low = rules.lowest, high = rules.highest, bound;
    if (low) { bound = scaled(low.value); if (number < bound || (number === bound && !low.inclusive)) { return false; } }
    if (high) { bound = scaled(high.value); if (number > bound || (number === bound && !high.inclusive)) { return false; } }
    return true;
  }
  function limitsText(rules, unit) {
    if (!hasLimits(rules)) { return ""; }
    var parts = [];
    if (rules.lowest) { parts.push((rules.lowest.inclusive ? "at least " : "more than ") + rules.lowest.value); }
    if (rules.highest) { parts.push((rules.highest.inclusive ? "at most " : "less than ") + rules.highest.value); }
    var text = parts.join(" and ") + (unit ? " " + unit : "");
    return text.charAt(0).toUpperCase() + text.slice(1);
  }
  function rulesText(rules, unit) {
    var parts = [limitsText(rules, unit)];
    if (rules && rules.step) { parts.push("Steps of " + rules.step + (unit ? " " + unit : "")); }
    return parts.filter(Boolean).join(". ");
  }
  function two(number) { return (number < 10 ? "0" : "") + number; }
  // The date a person typed from a label: {date: "YYYY-MM-DD", monthOnly: bool}, or null when it is
  // not one date. A month and a year alone mean the last day of that month (EXD-2). A two-digit
  // year is refused: 03/27 could be a day.
  function readDate(text) {
    var typed = String(text || "").trim(), m, year, month, day = null;
    if ((m = /^(\d{4})[-\/. ](\d{1,2})(?:[-\/. ](\d{1,2}))?$/.exec(typed))) {
      year = m[1]; month = m[2]; day = m[3];
    } else if ((m = /^(\d{1,2})[-\/. ](?:(\d{1,2})[-\/. ])?(\d{4})$/.exec(typed)) ||
               (m = /^(\d{2})(\d{2})?(\d{4})$/.exec(typed))) {
      month = m[1]; day = m[2]; year = m[3];
    } else { return null; }
    year = Number(year); month = Number(month);
    if (year < 1900 || year > 2199 || month < 1 || month > 12) { return null; }
    var last = new Date(Date.UTC(year, month, 0)).getUTCDate(), monthOnly = !day;
    day = monthOnly ? last : Number(day);
    if (day < 1 || day > last) { return null; }
    return {date: year + "-" + two(month) + "-" + two(day), monthOnly: monthOnly};
  }
  function dateHint(text) {
    if (!String(text || "").trim()) { return "Month and year, or the full date."; }
    var found = readDate(text);
    if (!found) { return "Not a date yet. Use MM/YYYY or MM/DD/YYYY."; }
    return "Date to record: " + found.date + (found.monthOnly ? " (last day of the month)" : "");
  }
  root.CyaObservation = {isNumber: isNumber, accepts: accepts, hasLimits: hasLimits, within: within,
    limitsText: limitsText, rulesText: rulesText, readDate: readDate, dateHint: dateHint};
})(typeof window === "undefined" ? globalThis : window);
