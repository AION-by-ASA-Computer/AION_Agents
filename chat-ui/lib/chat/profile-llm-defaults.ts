/**
 * Composer defaults derived from a profile's "Modelli LLM" settings.
 *
 * A profile (global YAML or private) may set the LLM provider and the
 * reasoning level its chats start with (`llm_provider`, `reasoning_level` on
 * the `GET /profiles` rows). `ChatWorkspace` applies the result when a profile
 * is selected or a new chat opens; the user can still change model and
 * thinking in the composer. Without profile settings the system default is
 * used: the provider marked `is_default` (as the model menu always preselected)
 * and thinking on at `medium`. Backend counterpart: src/runtime/profile_llm.py.
 */

import { DEFAULT_LLM_PROVIDER, type ProfileRow } from "@/lib/api/aion";

export type ReasoningEffortLevel = "min" | "medium" | "max";

/** Minimal provider shape (rows of `GET /v1/llm-providers`, enabled only). */
export type ProviderLite = { slug: string; is_default?: boolean };

export type ComposerLlmDefaults = {
  /** Provider slug to preselect; `null` = "Predefinito" (system default). */
  provider: string | null;
  thinkingEnabled: boolean;
  /** Effort to set; `null` keeps the current one (thinking turned off). */
  effort: ReasoningEffortLevel | null;
};

/** Provider slug chat-ui preselects when nothing more specific applies. */
export function systemDefaultProvider(providers: ProviderLite[]): string | null {
  return providers.find((p) => p.is_default)?.slug ?? null;
}

/**
 * Defaults for the composer from a profile row.
 *
 * - provider: the profile's one when it is enabled (listed), else the system
 *   default (a disabled/removed provider would be ignored by the backend too);
 * - reasoning: `off` → thinking off; `min|medium|max` → thinking on at that
 *   effort; unset → thinking on at `medium`.
 */
export function resolveComposerLlmDefaults(
  row: Pick<ProfileRow, "llm_provider" | "reasoning_level"> | null | undefined,
  providers: ProviderLite[],
): ComposerLlmDefaults {
  const wanted = row?.llm_provider || null;
  const provider =
    wanted && providers.some((p) => p.slug === wanted) ? wanted : systemDefaultProvider(providers);
  const level = row?.reasoning_level;
  if (level === "off") return { provider, thinkingEnabled: false, effort: null };
  if (level === "min" || level === "medium" || level === "max") {
    return { provider, thinkingEnabled: true, effort: level };
  }
  return { provider, thinkingEnabled: true, effort: "medium" };
}

/** Value of `llm_provider_name` for a turn: the picked slug, or the sentinel for "Predefinito". */
export function providerForRequest(selected: string | null): string {
  return selected || DEFAULT_LLM_PROVIDER;
}

/** Provider stored in a conversation's metadata → composer selection (sentinel → null). */
export function providerFromMetadata(value: unknown): string | null | undefined {
  if (typeof value !== "string" || !value) return undefined;
  return value === DEFAULT_LLM_PROVIDER ? null : value;
}
