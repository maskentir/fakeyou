import { z } from "zod";
import type { JoinProfileInput, JoinProfileOutput, MeView } from "@/api/types.gen";

export const MAX_VOCABULARY = 30;

export const joinProfileSchema = z.object({
  display_name: z.string().trim().min(1, "Give the twin a name people will see.").max(128),
  owner_name: z.string().trim().max(128),
  role: z.string().trim().min(1, "Say what the twin is there for.").max(500),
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

export type ProfileOwner = {
  ownerId: string;
  ownerName: string;
  twinId: string;
  twinName: string;
  language: MeView["meeting_language"];
};

export function fieldsFrom(
  profile: JoinProfileOutput | undefined,
  owner: ProfileOwner,
  missing = false,
): JoinProfileFields {
  const persona = profile?.persona;
  return {
    display_name: profile?.twin_name ?? persona?.display_name ?? owner.twinName,
    owner_name: persona?.owner_name ?? owner.ownerName,
    role: persona?.role ?? `${owner.ownerName}'s notetaker for engineering meetings`,
    vocabulary: (persona?.vocabulary ?? []).join(", "),
    ai_disclosure: persona?.ai_disclosure ?? (missing ? "upfront" : "when_asked"),
    conversation: profile?.conversation ?? false,
    remember: persona?.ingest_transcripts ?? true,
  };
}

export function profileFrom(
  values: JoinProfileValues,
  owner: ProfileOwner,
  current: JoinProfileOutput | undefined,
): JoinProfileInput {
  const recalls = values.remember && values.conversation;
  return {
    ...current,
    twin_name: values.display_name,
    audio: true,
    conversation: values.conversation,
    memory: recalls,
    persona: {
      ...current?.persona,
      owner_id: owner.ownerId,
      twin_id: owner.twinId,
      display_name: values.display_name,
      owner_name: values.owner_name || null,
      role: values.role,
      language: owner.language,
      vocabulary: values.vocabulary,
      ai_disclosure: values.ai_disclosure,
      ingest_transcripts: values.remember,
      allowed_tools: recalls ? ["recall_meeting_context"] : [],
    },
  };
}
