import { z } from "zod";

const name = (empty: string) =>
  z.string().trim().min(1, empty).max(120, "Keep it under 120 characters.");

export const twinSchema = z.object({
  displayName: name("Name the twin."),
});

export type TwinValues = z.output<typeof twinSchema>;

export const tokenSchema = z.object({
  name: name("Name the token."),
});

export type TokenValues = z.output<typeof tokenSchema>;

export const inviteSchema = z.object({
  email: z.string().trim().pipe(z.email("Write the email they will sign in with.")),
  displayName: name("Name the person."),
  isAdmin: z.boolean(),
});

export type InviteValues = z.output<typeof inviteSchema>;
