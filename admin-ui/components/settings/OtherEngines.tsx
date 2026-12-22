"use client";

/**
 * Settings → Audio, "Other engines": the catalogue a single microphone or
 * speaker may choose instead of the default. Saved row by row.
 */

import { useState } from "react";
import { Plus } from "lucide-react";
import { useT } from "@/lib/i18n/use-t";
import { Dialog } from "@/components/profiles/Dialog";
import { dangerBtn, ghostBtn, outlineBtn } from "@/components/ui/classes";
import { adminCall, errorText, k } from "@/components/devices/shared";
import { EngineForm } from "@/components/devices/EngineForm";
import { EngineTry } from "@/components/devices/EngineTry";
import { useEngines, type Engine, type EngineKind } from "@/components/devices/engines";
import { SectionHead, useSettingsReadOnly } from "./ui";

const m = `${k}.engine`;

function EngineList({ kind }: { kind: EngineKind }) {
  const t = useT();
  const readOnly = useSettingsReadOnly();
  const { engines, reload } = useEngines(kind);
  const [editing, setEditing] = useState<Engine | "new" | null>(null);
  const [deleting, setDeleting] = useState<Engine | null>(null);
  const [error, setError] = useState("");

  const remove = async (engine: Engine) => {
    const out = await adminCall(`/admin/speech/engines/${encodeURIComponent(engine.id)}`, "DELETE");
    setDeleting(null);
    if ("data" in out) reload();
    else setError(errorText(t, out));
  };

  return (
    <div className="space-y-3">
      <h3 className="text-sm font-semibold">{t(`${m}.list_${kind}`)}</h3>
      {engines.length === 0 && <p className="text-sm text-muted-foreground">{t(`${m}.none`)}</p>}
      <ul className="divide-y divide-border/60">
        {engines.map((engine) => (
          <li key={engine.id} className="flex flex-wrap items-center gap-3 py-2">
            <div className="min-w-0 flex-1 basis-48">
              <p className="text-sm">{engine.name}</p>
              <p className="break-all text-xs text-muted-foreground">
                {[engine.model, engine.base_url].filter(Boolean).join(" · ")}
                {!engine.enabled && ` · ${t(`${m}.disabled`)}`}
              </p>
            </div>
            {!readOnly && (
              <>
                <EngineTry id={engine.id} kind={kind} />
                <button type="button" className={outlineBtn} onClick={() => setEditing(engine)}>
                  {t(`${m}.change`)}
                </button>
                <button type="button" className={ghostBtn} onClick={() => setDeleting(engine)}>
                  {t(`${m}.delete`)}
                </button>
              </>
            )}
          </li>
        ))}
      </ul>
      {!readOnly && (
        <button type="button" className={outlineBtn} onClick={() => setEditing("new")}>
          <Plus className="h-4 w-4" aria-hidden />
          {t(`${m}.add`)}
        </button>
      )}
      {error && <p className="text-sm text-destructive">{error}</p>}
      {editing && (
        <EngineForm
          kind={kind}
          engine={editing === "new" ? undefined : editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null);
            reload();
          }}
        />
      )}
      {deleting && (
        <Dialog title={t(`${m}.delete_title`, { name: deleting.name })} closeLabel={t(`${k}.close`)} onClose={() => setDeleting(null)}>
          <p className="text-sm text-muted-foreground">{t(`${m}.delete_body`, { count: deleting.devices })}</p>
          <div className="mt-4 flex justify-end gap-2">
            <button type="button" className={ghostBtn} onClick={() => setDeleting(null)}>
              {t(`${k}.cancel`)}
            </button>
            <button type="button" className={dangerBtn} onClick={() => void remove(deleting)}>
              {t(`${m}.delete`)}
            </button>
          </div>
        </Dialog>
      )}
    </div>
  );
}

export function OtherEngines() {
  const t = useT();
  return (
    <div className="mt-10 flex flex-col gap-5 border-t border-border pt-8">
      <SectionHead title={t(`${m}.others_title`)} description={t(`${m}.others_hint`)} />
      <EngineList kind="stt" />
      <EngineList kind="tts" />
    </div>
  );
}
