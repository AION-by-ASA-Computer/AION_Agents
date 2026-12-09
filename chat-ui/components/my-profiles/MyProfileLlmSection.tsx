"use client";

/**
 * "Modelli LLM" tab of the private profile editor (chat-ui → I miei profili).
 *
 * Same content as the admin-ui profile editor tab: the base model (LLM
 * provider) and the reasoning level the profile's chats start with. The
 * composer applies them when the profile is selected and the user can still
 * change them per chat. "Predefinito" = system default (default model,
 * thinking medium). Backend counterpart: src/runtime/profile_llm.py.
 *
 * Layout: fills the editor tab like the skills/tools pickers. A one-line
 * summary of what new chats start with, the model as a dropdown (stays
 * compact with many providers), then the reasoning levels as a titled radio
 * list in the same row style as `BlockPicker`, every option with a short
 * explanation (the admin-ui shows them as a wide grid instead). Native radio
 * inputs give arrow-key navigation and screen-reader semantics.
 */

import { Check, TriangleAlert } from "lucide-react";

import { AppSelect } from "@/components/ui/radix-select";
import { cn } from "@/lib/cn";
import {
  PROFILE_REASONING_LEVELS,
  type LlmProviderOption,
  type ProfileReasoningLevel,
} from "@/lib/api/my-profiles";
import { useT } from "@/lib/i18n/use-t";

// Radio value for "not set" (system default).
const UNSET = "";
// Same meaning for the model dropdown: Radix Select needs a non-empty value.
const SELECT_UNSET = "__unset__";

/** One selectable row of a radio list. */
type Option = {
  value: string;
  label: string;
  detail?: string;
};

/** Round radio mark (the real input is visually hidden). */
function RadioMark({ on }: { on: boolean }) {
  return (
    <span
      aria-hidden
      className={cn(
        "flex h-[18px] w-[18px] shrink-0 items-center justify-center rounded-full border transition-colors duration-150",
        on ? "border-foreground bg-foreground text-background" : "border-muted-foreground/40",
      )}
    >
      {on ? <Check className="h-3 w-3" strokeWidth={3} /> : null}
    </span>
  );
}

/** Titled radio list in the picker row style; `value` "" = unset. */
function RadioList({
  name,
  title,
  hint,
  options,
  value,
  onSelect,
}: {
  name: string;
  title: string;
  hint: string;
  options: Option[];
  value: string;
  onSelect: (value: string) => void;
}) {
  return (
    <fieldset className="min-w-0 space-y-2.5">
      <legend className="px-1 text-sm font-semibold">{title}</legend>
      <p className="px-1 text-xs leading-relaxed text-muted-foreground">{hint}</p>
      <ul className="divide-y divide-border/50 overflow-hidden rounded-2xl border border-border/70 bg-card">
        {options.map((o) => {
          const on = value === o.value;
          return (
            <li key={o.value || "__unset"}>
              <label
                className={cn(
                  "flex cursor-pointer items-center gap-3.5 px-4 py-3 transition-colors hover:bg-secondary/50",
                  "has-[:focus-visible]:bg-secondary/60 has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-inset has-[:focus-visible]:ring-ring",
                  on && "bg-secondary/40",
                )}
              >
                <input
                  type="radio"
                  name={name}
                  value={o.value}
                  checked={on}
                  onChange={() => onSelect(o.value)}
                  className="sr-only"
                />
                <RadioMark on={on} />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm font-medium">{o.label}</span>
                  {o.detail ? (
                    <span
                      className="mt-0.5 block truncate text-xs text-muted-foreground"
                      title={o.detail}
                    >
                      {o.detail}
                    </span>
                  ) : null}
                </span>
              </label>
            </li>
          );
        })}
      </ul>
    </fieldset>
  );
}

export function MyProfileLlmSection({
  provider,
  reasoning,
  providers,
  onChange,
}: {
  provider: string | null;
  reasoning: ProfileReasoningLevel | null;
  /** Enabled providers; empty while loading or when none is configured. */
  providers: LlmProviderOption[];
  onChange: (patch: {
    llm_provider?: string | null;
    reasoning_level?: ProfileReasoningLevel | null;
  }) => void;
}) {
  const t = useT();
  const k = "myProfilesPage";

  const systemDefault = providers.find((p) => p.is_default) ?? null;
  const missing = !!provider && !providers.some((p) => p.slug === provider);
  const providerLabel = (p: LlmProviderOption) => p.display_name || p.model_name || p.slug;

  // Summary of the effective start values ("what a new chat gets").
  const chosen = providers.find((p) => p.slug === provider);
  const summaryModel = chosen
    ? providerLabel(chosen)
    : systemDefault
      ? t(`${k}.llm_summary_default_model`, { name: providerLabel(systemDefault) })
      : t(`${k}.llm_provider_default`);

  // Dropdown (not a list) so the tab stays compact however many providers
  // exist. Radix Select refuses "" as an item value, hence SELECT_UNSET.
  const modelItems = [
    { value: SELECT_UNSET, label: t(`${k}.llm_provider_default`) },
    ...providers.map((p) => ({
      value: p.slug,
      label: p.is_default
        ? `${providerLabel(p)} · ${t(`${k}.llm_badge_system_default`)}`
        : providerLabel(p),
    })),
    // A saved provider that was disabled or removed stays selectable, so the
    // user understands why the default is used and can pick another one.
    ...(missing
      ? [{ value: provider as string, label: `${provider} · ${t(`${k}.llm_badge_unavailable`)}` }]
      : []),
  ];
  // Line under the dropdown: what "Predefinito" resolves to, or the model id.
  const modelDetail = !provider
    ? systemDefault
      ? t(`${k}.llm_provider_default_desc_named`, { name: providerLabel(systemDefault) })
      : t(`${k}.llm_provider_default_desc`)
    : chosen && chosen.model_name && chosen.model_name !== chosen.display_name
      ? chosen.model_name
      : null;

  const reasoningOptions: Option[] = [
    { value: UNSET, label: t(`${k}.llm_reasoning_default`), detail: t(`${k}.llm_reasoning_default_desc`) },
    ...PROFILE_REASONING_LEVELS.map((level) => ({
      value: level,
      label: t(`${k}.llm_reasoning_${level}`),
      detail: t(`${k}.llm_reasoning_${level}_desc`),
    })),
  ];

  return (
    <div className="space-y-6">
      {/* What a new chat with this profile starts with. */}
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1 rounded-2xl border border-border/70 bg-secondary/40 px-4 py-3 text-sm">
        <span className="text-muted-foreground">{t(`${k}.llm_summary`)}</span>
        <span className="font-semibold">{summaryModel}</span>
        <span aria-hidden className="text-muted-foreground/60">·</span>
        <span className="font-semibold">
          {t(`${k}.llm_summary_reasoning`, { level: t(`${k}.llm_reasoning_${reasoning ?? "medium"}`) })}
        </span>
      </div>

      <div className="space-y-2.5">
        <label htmlFor="my-profile-llm-provider" className="block px-1 text-sm font-semibold">
          {t(`${k}.llm_provider_label`)}
        </label>
        <p className="px-1 text-xs leading-relaxed text-muted-foreground">{t(`${k}.llm_provider_hint`)}</p>
        <AppSelect
          id="my-profile-llm-provider"
          value={provider || SELECT_UNSET}
          onValueChange={(v) => onChange({ llm_provider: v === SELECT_UNSET ? null : v })}
          items={modelItems}
          triggerClassName="h-10 w-full max-w-md rounded-xl border-border/80 dark:border-white/15 bg-background dark:bg-black/50"
        />
        {missing ? (
          <p className="flex items-center gap-1.5 px-1 text-xs text-amber-700 dark:text-amber-300">
            <TriangleAlert className="h-3.5 w-3.5 shrink-0" aria-hidden />
            {t(`${k}.llm_provider_unavailable_desc`)}
          </p>
        ) : modelDetail ? (
          <p className={cn("px-1 text-xs text-muted-foreground", provider && "font-mono")}>{modelDetail}</p>
        ) : null}
        {providers.length === 0 ? (
          <p className="px-1 text-xs text-muted-foreground">{t(`${k}.llm_no_providers`)}</p>
        ) : null}
      </div>

      <RadioList
        name="my-profile-llm-reasoning"
        title={t(`${k}.llm_reasoning_label`)}
        hint={t(`${k}.llm_reasoning_hint`)}
        options={reasoningOptions}
        value={reasoning ?? UNSET}
        onSelect={(v) => onChange({ reasoning_level: (v || null) as ProfileReasoningLevel | null })}
      />
    </div>
  );
}
