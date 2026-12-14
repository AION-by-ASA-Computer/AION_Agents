"use client";

/**
 * "Modelli LLM" tab of the admin Profiles editor.
 *
 * Lets the admin pick the base model (LLM provider) and the reasoning level a
 * profile's chats start with. chat-ui applies them when the profile is
 * selected (the user can still change them in the composer); the backend uses
 * them as fallback for turns that specify nothing (API, automations,
 * Telegram; WhatsApp keeps its own channel thinking level first).
 * "Predefinito" means system default (default provider, thinking medium).
 * See src/runtime/profile_llm.py.
 *
 * Layout: fills the editor panel like the other tabs. A one-line summary of
 * what the profile's chats start with, then two settings rows (title + hint on
 * the left, control on the right when the panel is wide; container queries,
 * so it follows the panel width, not the viewport): the model as a dropdown
 * (stays compact with many providers), the reasoning levels as a full-width
 * radio grid where every option says what it does. Native radio inputs give
 * arrow-key navigation and screen-reader semantics for free.
 */

import { Check, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import { Select } from "@/components/ui/Select";
import { useT } from "@/lib/i18n/use-t";
import {
  REASONING_LEVELS,
  type LlmProviderOption,
  type Profile,
  type ReasoningLevel,
} from "@/components/profiles/useProfiles";

type Props = {
  provider: string | null;
  reasoning: ReasoningLevel | null;
  /** Enabled providers (`GET /v1/llm-providers`). */
  providers: LlmProviderOption[];
  readOnly?: boolean;
  onChange: (patch: Pick<Partial<Profile>, "llm_provider" | "reasoning_level">) => void;
};

// Radio values: "" is a valid <input value>, it stands for "not set".
const UNSET = "";

/** Settings row: title and hint on the left, the control on the right when the panel is wide. */
function SettingRow({ title, hint, children }: { title: string; hint: string; children: ReactNode }) {
  return (
    <section className="grid gap-3 @4xl:grid-cols-[minmax(12rem,16rem)_minmax(0,1fr)] @4xl:gap-8">
      <div className="px-1">
        <h3 className="text-sm font-semibold">{title}</h3>
        <p className="mt-1 max-w-[42ch] text-xs leading-relaxed text-muted-foreground">{hint}</p>
      </div>
      {children}
    </section>
  );
}

/** Round radio mark drawn next to each option (the real input is visually hidden). */
function RadioMark({ on }: { on: boolean }) {
  return (
    <span
      aria-hidden
      className={cn(
        "flex h-[18px] w-[18px] shrink-0 items-center justify-center rounded-full border transition-colors duration-150",
        on ? "border-foreground bg-foreground text-background" : "border-muted-foreground/40",
      )}
    >
      {on && <Check className="h-3 w-3" strokeWidth={3} />}
    </span>
  );
}

export function ProfileLlmSection({ provider, reasoning, providers, readOnly, onChange }: Props) {
  const t = useT();
  const k = "admin_profiles.llm";

  const systemDefault = providers.find((p) => p.is_default) ?? null;
  const missing = !!provider && !providers.some((p) => p.slug === provider);
  const providerLabel = (p: LlmProviderOption) => p.display_name || p.model_name || p.slug;

  // Summary of the effective start values ("what a new chat gets").
  const chosen = providers.find((p) => p.slug === provider);
  const summaryModel = chosen
    ? providerLabel(chosen)
    : systemDefault
      ? t(`${k}.summary_default_model`, { name: providerLabel(systemDefault) })
      : t(`${k}.provider_default`);
  const summaryReasoning = t(`${k}.reasoning_${reasoning ?? "medium"}`);

  // Dropdown (not a list) so the tab stays compact however many providers
  // the tenant configures; the secondary line carries the technical model id.
  const modelOptions = [
    {
      value: UNSET,
      label: t(`${k}.provider_default`),
      description: systemDefault
        ? t(`${k}.provider_default_desc_named`, { name: providerLabel(systemDefault) })
        : t(`${k}.provider_default_desc`),
    },
    ...providers.map((p) => {
      const tech = p.model_name && p.model_name !== p.display_name ? p.model_name : "";
      return {
        value: p.slug,
        label: p.is_default
          ? `${providerLabel(p)} · ${t(`${k}.badge_system_default`)}`
          : providerLabel(p),
        description: tech || undefined,
      };
    }),
    // Keep a saved provider selectable when it is disabled or deleted, so the
    // admin sees why chats fall back to the default and can change it.
    ...(missing
      ? [
          {
            value: provider as string,
            label: `${provider} · ${t(`${k}.badge_unavailable`)}`,
            description: t(`${k}.provider_unavailable_desc`),
          },
        ]
      : []),
  ];

  const reasoningOptions: { value: string; label: string; desc: string }[] = [
    { value: UNSET, label: t(`${k}.reasoning_default`), desc: t(`${k}.reasoning_default_desc`) },
    ...REASONING_LEVELS.map((level) => ({
      value: level,
      label: t(`${k}.reasoning_${level}`),
      desc: t(`${k}.reasoning_${level}_desc`),
    })),
  ];

  return (
    <div className="@container flex flex-col gap-8">
      {/* What a new chat with this profile starts with. */}
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1 rounded-2xl border border-border/70 bg-secondary/40 px-4 py-3 text-sm">
        <span className="text-muted-foreground">{t(`${k}.summary`)}</span>
        <span className="font-semibold">{summaryModel}</span>
        <span aria-hidden className="text-muted-foreground/60">·</span>
        <span className="font-semibold">{t(`${k}.summary_reasoning`, { level: summaryReasoning })}</span>
      </div>

      <SettingRow title={t(`${k}.provider_label`)} hint={t(`${k}.provider_hint`)}>
        <div className="flex min-w-0 max-w-xl flex-col gap-2">
          <Select
            value={provider ?? UNSET}
            onChange={(v) => onChange({ llm_provider: v || null })}
            options={modelOptions}
            disabled={readOnly}
            aria-label={t(`${k}.provider_label`)}
          />
          {missing && (
            <p className="flex items-center gap-1.5 px-1 text-xs text-warning">
              <TriangleAlert className="h-3.5 w-3.5 shrink-0" aria-hidden />
              {t(`${k}.provider_unavailable_desc`)}
            </p>
          )}
          {providers.length === 0 && (
            <p className="px-1 text-xs text-muted-foreground">{t(`${k}.no_providers`)}</p>
          )}
        </div>
      </SettingRow>

      <SettingRow title={t(`${k}.reasoning_label`)} hint={t(`${k}.reasoning_hint`)}>
        {/* The fieldset is the container: the option grid follows the control column's width. */}
        <fieldset disabled={readOnly} className="@container min-w-0">
          <legend className="sr-only">{t(`${k}.reasoning_label`)}</legend>
          <div className="grid grid-cols-1 gap-2 @sm:grid-cols-2 @3xl:grid-cols-5">
            {reasoningOptions.map((opt) => {
              const on = (reasoning ?? UNSET) === opt.value;
              return (
                <label
                  key={opt.value || "__unset"}
                  className={cn(
                    "flex cursor-pointer flex-col gap-2 rounded-2xl border px-3.5 py-3 transition-colors",
                    "has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring/50 has-[:focus-visible]:ring-offset-2 has-[:focus-visible]:ring-offset-background",
                    on ? "border-foreground bg-secondary/40" : "border-border/70 bg-card",
                    !readOnly && !on && "hover:border-foreground/25 hover:bg-secondary/40",
                    readOnly && "cursor-default",
                  )}
                >
                  <input
                    type="radio"
                    name="profile-llm-reasoning"
                    value={opt.value}
                    checked={on}
                    onChange={() => onChange({ reasoning_level: (opt.value || null) as ReasoningLevel | null })}
                    className="sr-only"
                  />
                  <span className="flex items-center gap-2.5">
                    <RadioMark on={on} />
                    <span className="text-sm font-medium">{opt.label}</span>
                  </span>
                  <span className="text-xs leading-relaxed text-muted-foreground">{opt.desc}</span>
                </label>
              );
            })}
          </div>
          <p className="mt-3 px-1 text-xs text-muted-foreground">{t(`${k}.channels_note`)}</p>
        </fieldset>
      </SettingRow>
    </div>
  );
}
