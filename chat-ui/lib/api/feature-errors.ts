/**
 * Shared handling of the `403 feature_not_allowed` refusal.
 *
 * The backend (`src/api/chat_features.py`) answers
 * `{"detail": {"code": "feature_not_allowed", "feature": "<id>", "message": ...}}`
 * when the caller's groups do not allow one of the chat-ui functions gated by
 * `chat_feature` rules (private profiles, schedules, WhatsApp, Telegram). The
 * API clients (`lib/api/aion.ts` cron calls, `whatsapp.ts`, `telegram.ts`,
 * `my-profiles.ts`) keep the backend code on their error objects; components
 * use `isFeatureNotAllowed` to swap the raw English message for the translated
 * `features.not_allowed` text.
 */

/** Backend `detail.code` of a refused chat feature. */
export const FEATURE_NOT_ALLOWED = "feature_not_allowed";

/** True if `err` is an API error carrying the `feature_not_allowed` code. */
export function isFeatureNotAllowed(err: unknown): boolean {
  return (
    !!err &&
    typeof err === "object" &&
    (err as { code?: unknown }).code === FEATURE_NOT_ALLOWED
  );
}
