import { ApiError } from "@/lib/api-error";

const STALE_CURSOR = "cursor_stale";
const STALE_REVIEW = new Set(["decision_lineage.revision_stale", "decision_lineage.locked"]);

export function isStaleCursor(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.code === "input.invalid" &&
    error.message.includes(STALE_CURSOR)
  );
}

export function isStaleReview(error: unknown): boolean {
  return error instanceof ApiError && STALE_REVIEW.has(error.code);
}
