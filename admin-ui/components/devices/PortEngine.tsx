"use client";

/** Engine choice of the microphone or speaker connected to a company port, saved at once. */

import { useState } from "react";
import { useT } from "@/lib/i18n/use-t";
import { adminCall, errorText } from "@/components/devices/shared";
import { EngineChoice } from "@/components/devices/EngineChoice";
import { EngineForm } from "@/components/devices/EngineForm";
import { useEngines, type EngineKind } from "@/components/devices/engines";

export function PortEngine({
  kind,
  nodeId,
  childId,
  value,
  own,
  onSaved,
}: {
  kind: EngineKind;
  nodeId: string;
  childId: string;
  value: string | null;
  own: boolean;
  onSaved: () => void;
}) {
  const t = useT();
  const { engines, defaultName, reload } = useEngines(kind);
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const save = async (speech_engine: string | null) => {
    setBusy(true);
    setError("");
    const out = await adminCall(`/admin/devices/${nodeId}/children/${childId}`, "PATCH", { speech_engine });
    setBusy(false);
    if ("data" in out) onSaved();
    else setError(errorText(t, out));
  };

  return (
    <div className="basis-full">
      <div className="max-w-md">
        <EngineChoice kind={kind} value={value} engines={engines} defaultName={defaultName} own={own} disabled={busy} onChange={(v) => void save(v)} onAdd={() => setAdding(true)} />
      </div>
      {error && <p className="mt-1 text-sm text-destructive">{error}</p>}
      {adding && (
        <EngineForm
          kind={kind}
          onClose={() => setAdding(false)}
          onSaved={(engine) => {
            setAdding(false);
            reload();
            void save(engine.id);
          }}
        />
      )}
    </div>
  );
}
