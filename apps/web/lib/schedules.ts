/** Scheduled assistants in words (services/schedules.py). */

export const WEEKDAYS = [
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
  "Sunday",
] as const;

export type Cadence = "daily" | "weekdays" | "weekly";

/** "Every weekday at 09:00, Asia/Kolkata time". */
export function describeTiming(s: {
  cadence: Cadence;
  weekday?: number | null;
  at: string;
  timezone: string;
}): string {
  const when =
    s.cadence === "daily"
      ? "Every day"
      : s.cadence === "weekdays"
        ? "Every weekday"
        : `Every ${WEEKDAYS[s.weekday ?? 0]}`;
  return `${when} at ${s.at}, ${s.timezone.replace(/_/g, " ")} time`;
}

/** How the last run went, in a word the page can show next to its note. */
export function lastRunWords(status: string | null | undefined): string | null {
  switch (status) {
    case "delivered":
      return "Delivered";
    case "partial":
      return "Partly delivered";
    case "failed":
      return "Nothing delivered";
    case "nobody":
      return "Nobody to ask";
    default:
      return null;
  }
}

/** The browser's own time zone, the default for a new schedule. */
export function browserZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}
