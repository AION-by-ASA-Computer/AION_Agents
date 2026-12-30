"use client";

/**
 * Settings of an installed plugin: who gives the credentials (each user in chat, or
 * the organisation once) and the values its servers need.
 *
 * Secrets are entered here only when the organisation gives them, and are never
 * shown again: an empty field keeps the stored one. A plain value filled in here
 * applies to everybody and is no longer asked to the users.
 */
import { useState } from "react";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { inputCls } from "@/components/ui/classes";
import { errorText, pluginsApi, type PluginDetail, type PluginField } from "./api";
import { Section, Spinner } from "./parts";

/** `name`: shown when the form is of a plugin contained in the open one. */
export function SettingsForm({ plugin, name, onSaved }: { plugin: PluginDetail; name?: string; onSaved: (p: PluginDetail) => void }) {
  const t = useT();
  const fields = plugin.fields ?? [];
  const [mode, setMode] = useState(plugin.mode ?? "per_user");
  /** Only what the admin touched; `null` clears a stored secret. */
  const [draft, setDraft] = useState<Record<string, string | null>>({});
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  if (fields.length === 0) return null;

  const secrets = fields.some((f) => f.sensitive);
  const locked = !plugin.manageable;
  const save = async () => {
    setSaving(true);
    setMessage(null);
    try {
      // Secrets typed before switching back to "each user" are not sent.
      const values = Object.fromEntries(Object.entries(draft).filter(([key]) => mode === "org_shared" || !fields.find((f) => f.key === key)?.sensitive));
      onSaved(await pluginsApi.configure(plugin.id, { mode: secrets ? mode : undefined, values }));
      setDraft({});
      setMessage({ ok: true, text: t("admin_plugins.settings.saved") });
    } catch (e) {
      setMessage({ ok: false, text: errorText(e, t) });
    } finally {
      setSaving(false);
    }
  };

  const input = (f: PluginField) => {
    const id = `plugin-field-${plugin.id}-${f.key}`;
    const set = (value: string | null) => setDraft((d) => ({ ...d, [f.key]: value }));
    if (f.sensitive && mode === "per_user") return <p id={id} className="text-[13px] text-muted-foreground">{t("admin_plugins.settings.by_user")}</p>;
    if (f.type === "boolean") {
      const on = (draft[f.key] ?? plugin.values?.[f.key] ?? f.default ?? "false") === "true";
      return <input id={id} type="checkbox" checked={on} disabled={locked} onChange={(e) => set(String(e.target.checked))} className="h-4 w-4" />;
    }
    const stored = plugin.secrets_set?.includes(f.key);
    return (
      <div className="flex items-center gap-2">
        <input
          id={id}
          type={f.sensitive ? "password" : f.type === "number" ? "number" : "text"}
          autoComplete={f.sensitive ? "new-password" : "off"}
          disabled={locked}
          value={draft[f.key] ?? (f.sensitive ? "" : (plugin.values?.[f.key] ?? ""))}
          onChange={(e) => set(e.target.value)}
          placeholder={f.sensitive ? t(`admin_plugins.settings.${draft[f.key] === null ? "will_clear" : stored ? "keep" : "not_set"}`) : (f.default ?? t("admin_plugins.settings.by_user"))}
          className={inputCls}
        />
        {f.sensitive && stored && !locked ? (
          <button type="button" className="pl-btn" onClick={() => set(null)}>
            {t("admin_plugins.settings.clear")}
          </button>
        ) : null}
      </div>
    );
  };

  return (
    <Section title={name ? `${t("admin_plugins.settings.title")} · ${name}` : t("admin_plugins.settings.title")} lead={t("admin_plugins.settings.lead")}>
      <form
        className="space-y-6"
        onSubmit={(e) => {
          e.preventDefault();
          void save();
        }}
      >
        {secrets ? (
          <fieldset disabled={locked}>
            <legend className="mb-2.5 text-[13px] font-semibold">{t("admin_plugins.settings.mode")}</legend>
            <div className="pl-tiles">
              {(["per_user", "org_shared"] as const).map((m) => (
                <label key={m} className="pl-choice">
                  <input type="radio" name={`plugin-mode-${plugin.id}`} checked={mode === m} onChange={() => setMode(m)} className="mt-1" />
                  <span>
                    <span className="block text-[14px] font-semibold">{t(`admin_plugins.settings.${m}`)}</span>
                    <span className="mt-0.5 block text-[13px] text-muted-foreground">{t(`admin_plugins.settings.${m}_hint`)}</span>
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
        ) : null}
        <div className="pl-panel space-y-5 p-5">
          {/* The admin must act: users never see a form for these. */}
          {plugin.missing_settings.length ? <p className="text-[13px] text-amber-800 dark:text-amber-200">{t("admin_plugins.settings.missing")}</p> : null}
          <div className={cn("grid gap-5", fields.length > 1 ? "@[820px]:grid-cols-2" : "max-w-[560px]")}>
            {fields.map((f) => (
              <div key={f.key} className="flex min-w-0 flex-col gap-1">
                <label htmlFor={`plugin-field-${plugin.id}-${f.key}`} className="flex flex-wrap items-baseline gap-x-2 text-[13px] font-medium">
                  {f.title || f.key}
                  {f.required ? <span className="text-[11px] font-normal text-muted-foreground">{t("admin_plugins.settings.required")}</span> : null}
                </label>
                {f.description ? <p className="text-xs text-muted-foreground">{f.description}</p> : null}
                <div className="mt-auto pt-0.5">{input(f)}</div>
              </div>
            ))}
          </div>
          {locked ? null : (
            <div className="flex flex-wrap items-center gap-3">
              <button type="submit" disabled={saving || (mode === (plugin.mode ?? "per_user") && Object.keys(draft).length === 0)} className="pl-btn pri">
                {saving ? <Spinner /> : null}
                {t("admin_plugins.settings.save")}
              </button>
              {message ? (
                <span role={message.ok ? "status" : "alert"} className={cn("text-[13px]", message.ok ? "text-muted-foreground" : "text-destructive")}>
                  {message.text}
                </span>
              ) : null}
            </div>
          )}
        </div>
      </form>
    </Section>
  );
}
