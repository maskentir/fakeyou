import { z } from "zod";
import type { JoinProfileInput, JoinProfileOutput } from "@/api/types.gen";

export const MAX_VOCABULARY = 30;

export const joinProfileSchema = z.object({
  display_name: z.string().trim().min(1, "Give the twin a name people will see.").max(128),
  owner_name: z.string().trim().max(128),
  role: z.string().trim().min(1, "Say what the twin is there for.").max(500),
  language: z.enum(["en", "id"]),
  vocabulary: z
    .string()
    .transform((text) =>
      text
        .split(",")
        .map((term) => term.trim())
        .filter(Boolean),
    )
    .pipe(
      z
        .array(z.string().max(64, "Keep each term under 64 characters."))
        .max(MAX_VOCABULARY, `Use at most ${MAX_VOCABULARY} terms.`),
    ),
  ai_disclosure: z.enum(["when_asked", "upfront"]),
  conversation: z.boolean(),
  remember: z.boolean(),
});

export type JoinProfileFields = z.input<typeof joinProfileSchema>;
export type JoinProfileValues = z.output<typeof joinProfileSchema>;

export function fieldsFrom(
  profile: JoinProfileOutput | undefined,
  ownerName: string,
): JoinProfileFields {
  const persona = profile?.persona;
  return {
    display_name: persona?.display_name ?? `${ownerName}'s twin`,
    owner_name: persona?.owner_name ?? ownerName,
    role: persona?.role ?? `${ownerName}'s notetaker for engineering meetings`,
    language: persona?.language ?? "en",
    vocabulary: (persona?.vocabulary ?? []).join(", "),
    ai_disclosure: persona?.ai_disclosure ?? "when_asked",
    conversation: profile?.conversation ?? false,
    remember: persona?.ingest_transcripts ?? true,
  };
}

export function profileFrom(
  values: JoinProfileValues,
  identity: { owner_id: string; twin_id: string },
  current: JoinProfileOutput | undefined,
): JoinProfileInput {
  return {
    ...current,
    audio: true,
    conversation: values.conversation,
    memory: values.remember,
    persona: {
      ...current?.persona,
      ...identity,
      display_name: values.display_name,
      owner_name: values.owner_name || null,
      role: values.role,
      language: values.language,
      vocabulary: values.vocabulary,
      ai_disclosure: values.ai_disclosure,
      ingest_transcripts: values.remember,
      allowed_tools: values.remember ? ["recall_meeting_context"] : [],
    },
  };
}
