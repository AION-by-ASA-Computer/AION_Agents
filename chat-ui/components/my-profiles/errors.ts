/**
 * Translated message for a failed private-profile call: known backend codes
 * (`src/access/private_profiles.py`) get a friendly text, anything else
 * shows the raw message. `feature_not_allowed` (the `private_profiles` chat
 * feature is not allowed by the user's groups) uses the shared text.
 */

import { isFeatureNotAllowed } from "@/lib/api/feature-errors";
import { MyProfilesError } from "@/lib/api/my-profiles";

type T = (key: string, vars?: Record<string, string | number>) => string;

const KNOWN = new Set(["items_not_allowed", "private_profiles_limit", "private_profiles_not_allowed", "profile_not_found", "wizard_failed"]);

export function describeSaveError(err: unknown, t: T): string {
  if (isFeatureNotAllowed(err)) return t("features.not_allowed");
  if (err instanceof MyProfilesError && KNOWN.has(err.code)) return t(`myProfilesPage.error_${err.code}`);
  return t("myProfilesPage.error_generic", { error: err instanceof Error ? err.message : String(err) });
}
