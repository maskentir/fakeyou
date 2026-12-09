import { z } from "zod";
import type { OwnerModelItemBody, OwnerModelRevisionView } from "@/api/types.gen";

export const itemSchema = z.object({
  kind: z.enum(["position", "preference", "decision_rule", "style_example", "fact"]),
  topic: z
    .string()
    .trim()
    .min(1, "Name the topic.")
    .max(120, "Keep the topic under 120 characters.")
    .refine((value) => !value.includes("\0"), "Remove the control character first."),
  statement: z
    .string()
    .trim()
    .min(1, "Write what the twin may stand behind.")
    .max(2000, "Keep it under 2000 characters.")
    .refine((value) => !value.includes("\0"), "Remove the control character first."),
  reason: z
    .string()
    .trim()
    .max(2000, "Keep the reason under 2000 characters.")
    .refine((value) => !value.includes("\0"), "Remove the control character first."),
  confidence: z.enum(["firm", "leaning"]),
  ownerOnly: z.boolean(),
  validAt: z.string().refine((value) => value === "" || new Date(value).getTime() <= Date.now(), {
    message: "A fact cannot be true from a moment still to come.",
  }),
});

export type ItemFields = z.input<typeof itemSchema>;
export type ItemValues = z.output<typeof itemSchema>;

function localInput(iso: string | null): string {
  if (iso === null) {
    return "";
  }
  const at = new Date(iso);
  const offset = at.getTimezoneOffset() * 60_000;
  return new Date(at.getTime() - offset).toISOString().slice(0, 16);
}

export function fieldsFrom(item: OwnerModelRevisionView | undefined): ItemFields {
  return {
    kind: item?.kind ?? "position",
    topic: item?.topic ?? "",
    statement: item?.statement ?? "",
    reason: item?.reason ?? "",
    confidence: item?.confidence ?? "firm",
    ownerOnly: item?.disclosure === "owner_only",
    validAt: localInput(item?.valid_at ?? null),
  };
}

export function bodyFrom(values: ItemValues, keptValidAt?: string | null): OwnerModelItemBody {
  const typed = values.validAt ? new Date(values.validAt).toISOString() : null;
  const validAt = keptValidAt === undefined ? typed : keptValidAt;
  return {
    kind: values.kind,
    topic: values.topic,
    statement: values.statement,
    reason: values.reason || null,
    confidence: values.confidence,
    disclosure: values.ownerOnly ? "owner_only" : "room_speakable",
    valid_at: values.kind === "fact" ? validAt : null,
  };
}
