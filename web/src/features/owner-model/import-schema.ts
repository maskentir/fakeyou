import { z } from "zod";

export const MAX_IMPORTED = 200;
export const MAX_STATEMENT = 2000;

function statements(text: string): string[] {
  return [
    ...new Set(
      text
        .split("\n")
        .map((line) => line.trim())
        .filter(Boolean),
    ),
  ];
}

const statementList = (label: string) =>
  z
    .string()
    .transform(statements)
    .pipe(
      z
        .array(
          z
            .string()
            .max(MAX_STATEMENT, `Keep each ${label} under ${MAX_STATEMENT} characters.`)
            .refine((value) => !value.includes("\0"), {
              message: `A ${label} contains a control character; remove it first.`,
            }),
        )
        .max(MAX_IMPORTED, `Use at most ${MAX_IMPORTED} lines.`),
    );

export const importSchema = z
  .object({
    facts: statementList("fact"),
    preferences: statementList("preference"),
  })
  .refine((values) => values.facts.length + values.preferences.length > 0, {
    message: "Write at least one line to import.",
    path: ["facts"],
  });

export type ImportFields = z.input<typeof importSchema>;
export type ImportValues = z.output<typeof importSchema>;

const knowledgeSchema = z.object({
  twin_id: z.string(),
  verified_facts: z.array(z.string()).default([]),
  goals: z.array(z.string()).default([]),
});

export function knowledgeFields(parsed: unknown, twinId: string): Partial<ImportFields> {
  if (
    typeof parsed !== "object" ||
    parsed === null ||
    Array.isArray(parsed) ||
    (!("verified_facts" in parsed) && !("goals" in parsed))
  ) {
    throw new Error(
      "That file is not a persona knowledge JSON with verified_facts and goals lists.",
    );
  }
  const knowledge = knowledgeSchema.safeParse(parsed);
  if (!knowledge.success) {
    throw new Error(
      "That file is not a persona knowledge JSON with verified_facts and goals lists.",
    );
  }
  if (knowledge.data.twin_id !== twinId) {
    throw new Error(`That file belongs to twin ${knowledge.data.twin_id}, not this one.`);
  }
  const entries = [...knowledge.data.verified_facts, ...knowledge.data.goals];
  if (entries.some((entry) => entry.includes("\n") || entry.includes("\r"))) {
    throw new Error(
      "That file has an entry with a line break in it; split it into separate lines first.",
    );
  }
  return {
    ...("verified_facts" in parsed ? { facts: knowledge.data.verified_facts.join("\n") } : {}),
    ...("goals" in parsed ? { preferences: knowledge.data.goals.join("\n") } : {}),
  };
}
