import { describe, expect, it } from "vitest";

import { describeTiming, lastRunWords } from "@/lib/schedules";

describe("describeTiming", () => {
  it("says the days, the time and the zone", () => {
    expect(describeTiming({ cadence: "weekdays", at: "09:00", timezone: "Asia/Kolkata" })).toBe(
      "Every weekday at 09:00, Asia/Kolkata time",
    );
    expect(describeTiming({ cadence: "daily", at: "18:30", timezone: "UTC" })).toBe(
      "Every day at 18:30, UTC time",
    );
    expect(
      describeTiming({ cadence: "weekly", weekday: 4, at: "08:00", timezone: "America/New_York" }),
    ).toBe("Every Friday at 08:00, America/New York time");
  });
});

describe("lastRunWords", () => {
  it("names each outcome, and nothing before the first run", () => {
    expect(lastRunWords("delivered")).toBe("Delivered");
    expect(lastRunWords("partial")).toBe("Partly delivered");
    expect(lastRunWords("failed")).toBe("Nothing delivered");
    expect(lastRunWords(null)).toBeNull();
  });
});
