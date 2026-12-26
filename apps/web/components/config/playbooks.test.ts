import { describe, expect, it } from "vitest";

import { playbookProblem } from "@/components/config/PlaybooksPanel";

const LAPTOP = {
  name: "Reset a laptop",
  when: "Someone's laptop won't start.",
  steps: "1. Hold the power button.",
};

describe("playbookProblem", () => {
  it("passes a complete playbook", () => {
    expect(playbookProblem(LAPTOP, ["Large refund"])).toBeNull();
  });

  it("asks for each field in turn", () => {
    expect(playbookProblem({ ...LAPTOP, name: "  " }, [])).toBe("Give it a name.");
    expect(playbookProblem({ ...LAPTOP, when: "" }, [])).toBe(
      "Say when the assistant should use it.",
    );
    expect(playbookProblem({ ...LAPTOP, steps: "\n" }, [])).toBe("Write its steps.");
  });

  it("refuses a name another playbook has, ignoring case and spaces", () => {
    expect(playbookProblem({ ...LAPTOP, name: " reset  A laptop" }, ["Reset a laptop"])).toBe(
      "Another playbook has this name.",
    );
  });
});
