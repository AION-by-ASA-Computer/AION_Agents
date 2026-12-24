"use client";

/**
 * "How to update" guide, opened from the new-version banner and release dialog.
 *
 * One tab per installation type (source build, hand-run GHCR compose,
 * `install.sh`), plus the automated switch from the first two to the managed
 * installation (`install.sh migrate`). It is shown to every panel user and only
 * reads `GET /admin/version-check`, to say whether the button is already there.
 * Commands are kept in sync with docs/deployment/migrate-compose-to-ghcr.md.
 */

import { useEffect, useState } from "react";
import { BookOpen, Check, CheckCircle2, Copy, ShieldCheck } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { outlineBtn } from "@/components/ui/classes";

const DOCS = "https://docs.aion-asa.com/agents";
const k = "update_guide";

type Kind = "build" | "ghcr" | "installer";

/** Steps per installation type: i18n key of the text plus the command to copy. */
const GUIDES: Record<Kind, { docs: string; steps: { text: string; command?: string }[] }> = {
  build: {
    docs: `${DOCS}/deployment/docker`,
    steps: [
      { text: "step_pull_code", command: "git pull --ff-only" },
      { text: "step_rebuild", command: "docker compose up -d --build" },
    ],
  },
  ghcr: {
    docs: `${DOCS}/opensource/releases`,
    steps: [
      { text: "step_pull_code", command: "git pull --ff-only" },
      { text: "step_set_version", command: "AION_VERSION=X.Y.Z" },
      { text: "step_pull_images", command: "docker compose -f docker-compose.ghcr.yml pull" },
      { text: "step_restart", command: "docker compose -f docker-compose.ghcr.yml up -d" },
    ],
  },
  installer: {
    docs: `${DOCS}/deployment/self-update`,
    steps: [
      { text: "step_button" },
      {
        text: "step_terminal",
        command:
          "curl -fsSL https://raw.githubusercontent.com/AION-by-ASA-Computer/AION_Agent/main/scripts/install.sh | bash -s -- upgrade",
      },
    ],
  },
};

const MIGRATION = [
  { text: "migrate_step_pull", command: "git pull --ff-only" },
  { text: "migrate_step_check", command: "bash scripts/install.sh migrate --dry-run" },
  { text: "migrate_step_run", command: "bash scripts/install.sh migrate" },
];

/** A shell command with a copy button. */
function Command({ value }: { value: string }) {
  const t = useT();
  const [copied, setCopied] = useState(false);
  return (
    <div className="mt-2 flex items-start gap-2 rounded-xl border border-border bg-secondary/60 px-3.5 py-2.5">
      <code className="min-w-0 flex-1 whitespace-pre-wrap break-all font-mono text-[13px] text-foreground">
        {value}
      </code>
      <button
        type="button"
        aria-label={t(`${k}.copy`)}
        title={t(`${k}.copy`)}
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(value);
            setCopied(true);
            setTimeout(() => setCopied(false), 2000);
          } catch {
            // Clipboard blocked (plain HTTP): the text stays selectable.
          }
        }}
        className="focus-ring shrink-0 rounded-lg p-1 text-muted-foreground transition-colors hover:text-foreground"
      >
        {copied ? <Check className="h-4 w-4 text-emerald-500" /> : <Copy className="h-4 w-4" />}
      </button>
    </div>
  );
}

/** Numbered list of steps. */
function Steps({ steps }: { steps: { text: string; command?: string }[] }) {
  const t = useT();
  return (
    <ol className="space-y-5">
      {steps.map((step, index) => (
        <li key={step.text} className="flex gap-3">
          <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-primary/10 text-sm font-semibold text-primary">
            {index + 1}
          </span>
          <div className="min-w-0 flex-1 pt-0.5">
            <p className="text-sm text-foreground">{t(`${k}.${step.text}`)}</p>
            {step.command && <Command value={step.command} />}
          </div>
        </li>
      ))}
    </ol>
  );
}

export default function UpdateGuidePage() {
  const t = useT();
  const [kind, setKind] = useState<Kind>("build");
  const [status, setStatus] = useState<{ current: string; button: boolean } | null>(null);

  // The button being available proves this is already a managed installation.
  useEffect(() => {
    let active = true;
    apiFetch(`${apiBase()}/admin/version-check`)
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (!active || !d) return;
        setStatus({ current: d.current, button: Boolean(d.self_update_supported) });
        if (d.self_update_supported) setKind("installer");
      })
      .catch(() => {
        // The guide is static: without the status it is still complete.
      });
    return () => {
      active = false;
    };
  }, []);

  const guide = GUIDES[kind];
  const card = "rounded-2xl border border-border bg-card p-5 shadow-sm sm:p-6";

  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <header className="space-y-1.5">
        <h1 className="text-2xl font-semibold tracking-tight">{t(`${k}.title`)}</h1>
        <p className="text-sm text-muted-foreground">{t(`${k}.intro`)}</p>
        {status && (
          <p className="text-sm text-muted-foreground">
            {t(`${k}.installed`, { version: status.current })}
          </p>
        )}
      </header>

      {status?.button && (
        <div className="flex items-center gap-2.5 rounded-2xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-sm">
          <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-500" aria-hidden />
          {t(`${k}.button_ready`)}
        </div>
      )}

      <div role="tablist" aria-label={t(`${k}.choose`)} className="grid gap-2 sm:grid-cols-3">
        {(Object.keys(GUIDES) as Kind[]).map((id) => (
          <button
            key={id}
            type="button"
            role="tab"
            aria-selected={kind === id}
            onClick={() => setKind(id)}
            className={cn(
              "focus-ring rounded-2xl border px-4 py-3 text-left transition-colors",
              kind === id ? "border-primary bg-primary/5" : "border-border bg-card hover:bg-secondary",
            )}
          >
            <span className="block text-sm font-semibold">{t(`${k}.${id}_title`)}</span>
            <span className="mt-0.5 block text-xs text-muted-foreground">{t(`${k}.${id}_hint`)}</span>
          </button>
        ))}
      </div>

      <section role="tabpanel" className={cn(card, "space-y-5")}>
        <Steps steps={guide.steps} />
        <a href={guide.docs} target="_blank" rel="noopener noreferrer" className={outlineBtn}>
          <BookOpen className="h-4 w-4" aria-hidden />
          {t(`${k}.docs`)}
        </a>
      </section>

      {kind !== "installer" && (
        <section className={cn(card, "space-y-4 border-primary/30")}>
          <div className="space-y-1.5">
            <h2 className="flex items-center gap-2 text-lg font-semibold">
              <ShieldCheck className="h-5 w-5 text-primary" aria-hidden />
              {t(`${k}.migrate_title`)}
            </h2>
            <p className="text-sm text-muted-foreground">{t(`${k}.migrate_intro`)}</p>
          </div>
          <Steps steps={MIGRATION} />
          <p className="text-sm text-muted-foreground">{t(`${k}.migrate_after`)}</p>
          <a
            href={`${DOCS}/deployment/migrate-compose-to-ghcr`}
            target="_blank"
            rel="noopener noreferrer"
            className={outlineBtn}
          >
            <BookOpen className="h-4 w-4" aria-hidden />
            {t(`${k}.docs`)}
          </a>
        </section>
      )}
    </div>
  );
}
