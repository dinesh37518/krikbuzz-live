/**
 * Shared India Standard Time (Asia/Kolkata, UTC+05:30) date/time formatting utilities.
 *
 * Krikbuzz Live always defaults to IST regardless of the visitor's browser timezone.
 * Source timestamps stay stored in UTC ISO strings and convert strictly at presentation time.
 */

export const DEFAULT_TIMEZONE = "Asia/Kolkata";

const IST_KEY_FORMATTER = new Intl.DateTimeFormat("en-CA", {
  timeZone: DEFAULT_TIMEZONE,
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

const IST_TIME_FORMATTER = new Intl.DateTimeFormat("en-IN", {
  timeZone: DEFAULT_TIMEZONE,
  hour: "2-digit",
  minute: "2-digit",
  hour12: true,
});

const IST_DAY_MONTH_FORMATTER = new Intl.DateTimeFormat("en-IN", {
  timeZone: DEFAULT_TIMEZONE,
  day: "numeric",
  month: "short",
});

const IST_FULL_DATE_FORMATTER = new Intl.DateTimeFormat("en-IN", {
  timeZone: DEFAULT_TIMEZONE,
  day: "numeric",
  month: "short",
  year: "numeric",
});

function parseDate(value: string | Date | null | undefined): Date | null {
  if (!value) return null;
  const date = value instanceof Date ? value : new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

/** Return YYYY-MM-DD in Asia/Kolkata for a UTC ISO string or Date. */
export function getIstDateKey(value: string | Date | null | undefined): string | null {
  const date = parseDate(value);
  if (!date) return null;
  const parts = IST_KEY_FORMATTER.formatToParts(date);
  const year = parts.find((p) => p.type === "year")?.value;
  const month = parts.find((p) => p.type === "month")?.value;
  const day = parts.find((p) => p.type === "day")?.value;
  return year && month && day ? `${year}-${month}-${day}` : null;
}

function shiftIstDateKey(dateKey: string, deltaDays: number): string {
  const [y, m, d] = dateKey.split("-").map(Number);
  const shifted = new Date(Date.UTC(y ?? 2026, (m ?? 1) - 1, (d ?? 1) + deltaDays));
  return shifted.toISOString().slice(0, 10);
}

/** True when the given timestamp falls on the current Asia/Kolkata calendar date. */
export function isMatchTodayIst(iso: string | Date | null | undefined, now: Date = new Date()): boolean {
  const target = getIstDateKey(iso);
  const today = getIstDateKey(now);
  return Boolean(target && today && target === today);
}

/** True when the given timestamp falls on tomorrow's Asia/Kolkata calendar date. */
export function isMatchTomorrowIst(iso: string | Date | null | undefined, now: Date = new Date()): boolean {
  const target = getIstDateKey(iso);
  const today = getIstDateKey(now);
  return Boolean(target && today && target === shiftIstDateKey(today, 1));
}

function formatTimePartIst(date: Date): string {
  return IST_TIME_FORMATTER.format(date).toUpperCase().replace(/\s+/g, " ").trim();
}

/**
 * Format match start time strictly in IST:
 * - "Today · 7:00 PM IST"
 * - "Tomorrow · 3:00 PM IST"
 * - "26 Dec · 2:30 PM IST"
 * Returns null if no reliable timestamp exists (never invents a time).
 */
export function formatMatchTimeIst(
  iso: string | Date | null | undefined,
  now: Date = new Date(),
): string | null {
  const date = parseDate(iso);
  if (!date) return null;
  const timeStr = `${formatTimePartIst(date)} IST`;
  if (isMatchTodayIst(date, now)) {
    return `Today · ${timeStr}`;
  }
  if (isMatchTomorrowIst(date, now)) {
    return `Tomorrow · ${timeStr}`;
  }
  const dayMonth = IST_DAY_MONTH_FORMATTER.format(date);
  return `${dayMonth} · ${timeStr}`;
}

/** Format completed match calendar date in IST (e.g. "25 Dec 2026"). */
export function formatMatchDateIst(iso: string | Date | null | undefined): string | null {
  const date = parseDate(iso);
  if (!date) return null;
  return IST_FULL_DATE_FORMATTER.format(date);
}

/**
 * Format an update timestamp strictly in the user's browser local timezone.
 * Returns null when absent or invalid (never fabricates a timestamp).
 */
export function formatLocalTimestamp(
  iso: string | Date | null | undefined,
  now: Date = new Date(),
): string | null {
  const date = parseDate(iso);
  if (!date) return null;
  try {
    const timeStr = new Intl.DateTimeFormat(undefined, {
      hour: "numeric",
      minute: "2-digit",
      hour12: true,
      timeZoneName: "short",
    })
      .format(date)
      .replace(/\s+/g, " ")
      .trim();
    const sameLocalDay =
      date.getFullYear() === now.getFullYear() &&
      date.getMonth() === now.getMonth() &&
      date.getDate() === now.getDate();
    if (sameLocalDay) {
      return `Today · ${timeStr}`;
    }
    const dayMonth = new Intl.DateTimeFormat(undefined, {
      day: "numeric",
      month: "short",
    }).format(date);
    return `${dayMonth} · ${timeStr}`;
  } catch {
    return null;
  }
}

/**
 * Format full match date and scheduled start time strictly in IST (Asia/Kolkata):
 * - With start time: "25 Dec 2026 · 09:00 AM IST"
 * - When source supplied a date without a time component: "25 Dec 2026"
 * - When no valid timestamp exists: null (never substitutes fetch time)
 */
export function formatMatchDateTimeIst(
  iso: string | Date | null | undefined,
  options?: { hasTime?: boolean },
): string | null {
  const date = parseDate(iso);
  if (!date) return null;
  const datePart = IST_FULL_DATE_FORMATTER.format(date);
  if (options?.hasTime === false) {
    return datePart;
  }
  const timePart = `${formatTimePartIst(date)} IST`;
  return `${datePart} · ${timePart}`;
}

/** Return the reliable series match label from API metadata (never invents numbering). */
export function getSeriesMatchLabel(match: {
  series_display_label?: string | null;
  match_number_label?: string | null;
}): string | null {
  const label = (match.series_display_label ?? match.match_number_label)?.trim();
  return label ? label : null;
}

/** Capitalize leading lowercase team names returned by upstream toss strings. */
export function formatTossText(toss: string | null | undefined): string | null {
  if (!toss) return null;
  const trimmed = toss.trim();
  if (!trimmed) return null;
  const match = trimmed.match(/^(.*?)(\s+(?:won\s+the\s+toss|elected|opted|opt)\b.*)$/i);
  if (!match) {
    return trimmed[0]!.toUpperCase() + trimmed.slice(1);
  }
  const team = match[1] ?? "";
  const rest = match[2] ?? "";
  if (team !== team.toLowerCase()) {
    return trimmed;
  }
  const titled = team
    .split(/\s+/)
    .map((w) => (w.length > 0 ? w[0]!.toUpperCase() + w.slice(1) : w))
    .join(" ");
  return `${titled}${rest}`;
}
