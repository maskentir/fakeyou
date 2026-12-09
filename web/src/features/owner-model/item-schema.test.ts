import { describe, expect, it } from "vitest";
import { bodyFrom, fieldsFrom, itemSchema } from "./item-schema";
import { item } from "./owner-model-fixtures";

describe("item schema", () => {
  it("turns the form into the api body", () => {
    const values = itemSchema.parse({
      kind: "position",
      topic: " Database ",
      statement: " Postgres first ",
      reason: "",
      confidence: "leaning",
      ownerOnly: true,
      validAt: "2026-12-01T10:00",
    });

    expect(bodyFrom(values)).toEqual({
      kind: "position",
      topic: "Database",
      statement: "Postgres first",
      reason: null,
      confidence: "leaning",
      disclosure: "owner_only",
      valid_at: null,
    });
  });

  it("keeps a fact's moment and reads a stored item back into the form", () => {
    const fact = item("f", { kind: "fact", valid_at: "2026-12-01T03:00:00Z", reason: "Signed" });
    const values = itemSchema.parse(fieldsFrom(fact));

    expect(bodyFrom(values)).toMatchObject({
      kind: "fact",
      reason: "Signed",
      disclosure: "room_speakable",
      valid_at: "2026-12-01T03:00:00.000Z",
    });
  });

  it("refuses an empty statement and an over-long topic", () => {
    const parsed = itemSchema.safeParse({ ...fieldsFrom(undefined), topic: "x".repeat(121) });

    expect(parsed.success).toBe(false);
    expect(parsed.error?.issues.map((issue) => issue.path[0])).toEqual(["topic", "statement"]);
  });

  it("rejects a fact that only becomes true in the future", () => {
    const fact = item("f", { kind: "fact" });
    const parsed = itemSchema.safeParse({ ...fieldsFrom(fact), validAt: "2999-01-01T00:00" });

    expect(parsed.success).toBe(false);
    expect(parsed.error?.issues.map((issue) => issue.path[0])).toEqual(["validAt"]);
  });

  it("keeps an untouched valid_at exactly as the server sent it", () => {
    const fact = item("f", { kind: "fact", valid_at: "2026-01-01T00:00:30.000Z" });
    const values = itemSchema.parse(fieldsFrom(fact));

    expect(bodyFrom(values, fact.valid_at).valid_at).toBe("2026-01-01T00:00:30.000Z");
    expect(bodyFrom(values).valid_at).not.toBe("2026-01-01T00:00:30.000Z");
  });

  it("drops a kept valid_at once the item stops being a fact", () => {
    const fact = item("f", { kind: "fact", valid_at: "2026-01-01T00:00:30.000Z" });
    const values = itemSchema.parse({ ...fieldsFrom(fact), kind: "position" });

    expect(bodyFrom(values, fact.valid_at).valid_at).toBeNull();
  });

  it("refuses a control character the server would reject", () => {
    const parsed = itemSchema.safeParse({
      ...fieldsFrom(undefined),
      topic: "Beta",
      statement: "bad\0line",
    });

    expect(parsed.success).toBe(false);
    expect(parsed.error?.issues.map((issue) => issue.path[0])).toEqual(["statement"]);
  });
});
