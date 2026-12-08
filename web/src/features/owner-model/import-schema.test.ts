import { describe, expect, it } from "vitest";
import { importSchema, knowledgeFields, MAX_IMPORTED } from "./import-schema";

describe("importSchema", () => {
  it("turns lines into trimmed statements without repeats or blanks", () => {
    const values = importSchema.parse({
      facts: "  Beta ships in October \n\nBeta ships in October\nRani owns the checklist",
      preferences: "",
    });

    expect(values.facts).toEqual(["Beta ships in October", "Rani owns the checklist"]);
    expect(values.preferences).toEqual([]);
  });

  it("refuses an empty import and an over-long list", () => {
    expect(importSchema.safeParse({ facts: " \n", preferences: "" }).success).toBe(false);
    const many = Array.from({ length: MAX_IMPORTED + 1 }, (_, index) => `Fact ${index}`).join("\n");
    expect(importSchema.safeParse({ facts: many, preferences: "" }).success).toBe(false);
  });

  it("refuses a line holding a control character the server would reject", () => {
    const parsed = importSchema.safeParse({ facts: "bad\0line", preferences: "" });

    expect(parsed.success).toBe(false);
    expect(parsed.error?.issues[0]?.message).toMatch(/control character/);
  });
});

describe("knowledgeFields", () => {
  it("fills the boxes from a persona knowledge file", () => {
    expect(
      knowledgeFields(
        { twin_id: "twin_1", verified_facts: ["A fact"], goals: ["A goal", "Another goal"] },
        "twin_1",
      ),
    ).toEqual({ facts: "A fact", preferences: "A goal\nAnother goal" });
  });

  it("only returns the lists the file actually carries", () => {
    expect(knowledgeFields({ twin_id: "twin_1", goals: ["Only goals"] }, "twin_1")).toEqual({
      preferences: "Only goals",
    });
  });

  it("refuses another twin's file and a file of the wrong shape", () => {
    expect(() =>
      knowledgeFields({ twin_id: "twin_2", verified_facts: [], goals: [] }, "twin_1"),
    ).toThrow(/belongs to twin twin_2/);
    expect(() => knowledgeFields({ facts: ["nope"] }, "twin_1")).toThrow(
      /not a persona knowledge JSON/,
    );
    expect(() => knowledgeFields({ verified_facts: "nope" }, "twin_1")).toThrow(
      /not a persona knowledge JSON/,
    );
    expect(() => knowledgeFields(null, "twin_1")).toThrow(/not a persona knowledge JSON/);
    expect(() => knowledgeFields({ verified_facts: ["No twin stamp"] }, "twin_1")).toThrow(
      /not a persona knowledge JSON/,
    );
  });

  it("refuses an entry holding a line break instead of splitting it quietly", () => {
    expect(() =>
      knowledgeFields({ twin_id: "twin_1", verified_facts: ["one\ntwo"], goals: [] }, "twin_1"),
    ).toThrow(/line break/);
  });
});
