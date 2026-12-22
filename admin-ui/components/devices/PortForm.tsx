"use client";

/**
 * One port of an agent: what it is for, who connects it and, for a company
 * port, which device (with "add and pair" without leaving the page).
 *
 * Saves with `PUT /admin/devices/ports/{agent}/{name}`.
 */

import { useState } from "react";
import { Plus } from "lucide-react";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { ghostBtn, inputCls, outlineBtn, solidBtn } from "@/components/ui/classes";
import { ChildDialog } from "@/components/devices/ChildDialog";
import { PairingDialog } from "@/components/devices/PairingDialog";
import { PendingApproval } from "@/components/devices/PendingApproval";
import { SpeechFields, speechBody, speechForm } from "@/components/devices/SpeechFields";
import { CONSENT_POLICIES, k, type Call, type Child, type DeviceNode, type PairingCode, type Port, type PortKind, type SpeechDefaults } from "@/components/devices/shared";

export function PortForm({
  kind,
  port,
  nodes,
  base,
  speechDefaults,
  busy,
  call,
  onSave,
  onClose,
}: {
  kind: PortKind;
  /** The port being edited; `null` for a new one. */
  port: Port | null;
  nodes: DeviceNode[];
  /** `/admin/devices/ports/{agent}`, for "Try". */
  base: string;
  speechDefaults: SpeechDefaults | null;
  busy: boolean;
  call: Call;
  onSave: (name: string, body: Record<string, unknown>) => void;
  onClose: () => void;
}) {
  const t = useT();
  const [name, setName] = useState(port?.name ?? t(`${k}.ports.default_name.${kind}`));
  const [by, setBy] = useState<Port["provided_by"]>(port?.provided_by ?? "company");
  const [device, setDevice] = useState(port?.device?.id ?? "");
  const [required, setRequired] = useState(port?.required ?? false);
  const [consent, setConsent] = useState<string>(port?.consent_min ?? "");
  const [description, setDescription] = useState(port?.description ?? "");
  const [facing, setFacing] = useState<string>(port?.facing ?? "");
  const [code, setCode] = useState<PairingCode | null>(null);
  const [approving, setApproving] = useState<{ node: DeviceNode; child: Child } | null>(null);

  const company = nodes.filter((n) => !n.private);
  const children = company.flatMap((node) => (node.children ?? []).filter((c) => c.class === kind).map((child) => ({ node, child })));
  const approved = children.filter((x) => x.child.approval_state === "approved");

  // Microphones and speakers: where recordings or texts go.
  const speechKind = kind === "microphone" || kind === "speaker" ? kind : null;
  const [speech, setSpeech] = useState(() => speechForm(kind, port?.speech ?? null));
  const [speechTouched, setSpeechTouched] = useState(false);
  const bound = by === "company" ? children.find((x) => x.child.id === device)?.child : undefined;
  // A connected company device that cannot do it itself; a person's device is not known here.
  const canOwn = !bound || bound.declared_capabilities.includes(kind === "speaker" ? "speaker.say" : "mic.transcribe");
  const mode = speech.mode === "device" && !canOwn ? "integrated" : speech.mode;
  // Sent only when chosen, so that saving something else needs no extra right.
  const sendSpeech = speechKind && (speechTouched || (port?.speech?.mode === "device" && !canOwn));

  const save = () =>
    onSave(name.trim(), {
      kind,
      provided_by: by,
      required,
      consent_min: consent || null,
      description: description.trim() || null,
      ...(kind === "camera" ? { facing: facing || null } : {}),
      ...(by === "company" ? { device_id: device || null } : {}),
      ...(sendSpeech ? { speech: speechBody({ ...speech, mode }) } : {}),
    });

  return (
    // Not a <form>: the inline approval and the dialogs below have their own.
    <div className="space-y-4 rounded-2xl border border-border bg-background p-4">
      <h3 className="text-sm font-semibold">{t(`${k}.ports.ability.${kind}`)}</h3>
      <label className="block text-sm font-medium">
        {t(`${k}.ports.name`)}
        {/* The name is the port's identity: renaming means a new port. */}
        <input className={cn(inputCls, "mt-1.5")} value={name} onChange={(e) => setName(e.target.value)} maxLength={64} readOnly={!!port} />
      </label>

      <fieldset>
        <legend className="text-sm font-medium">{t(`${k}.ports.who`)}</legend>
        <div className="mt-1.5 grid gap-2 sm:grid-cols-2">
          {(["company", "user"] as const).map((value) => (
            <label key={value} className={cn("flex cursor-pointer gap-2 rounded-xl border px-3 py-2", by === value ? "border-foreground" : "border-border")}>
              <input type="radio" name="provided_by" checked={by === value} onChange={() => setBy(value)} />
              <span>
                <span className="block text-sm font-medium">{t(`${k}.ports.by.${value}`)}</span>
                <span className="block text-xs text-muted-foreground">{t(`${k}.ports.by.${value}_hint`)}</span>
              </span>
            </label>
          ))}
        </div>
      </fieldset>

      {kind === "camera" && (
        <label className="block text-sm font-medium">
          {t(`${k}.ports.which_camera`)}
          <select className={cn(inputCls, "mt-1.5")} value={facing} onChange={(e) => setFacing(e.target.value)}>
            <option value="">{t(`${k}.ports.facing.any`)}</option>
            <option value="front">{t(`${k}.ports.facing.front`)}</option>
            <option value="back">{t(`${k}.ports.facing.back`)}</option>
          </select>
          <span className="mt-1 block text-xs font-normal text-muted-foreground">{t(`${k}.ports.which_camera_hint`)}</span>
        </label>
      )}

      {by === "company" && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-end gap-2">
            <label className="block min-w-0 flex-1 basis-56 text-sm font-medium">
              {t(`${k}.ports.device`)}
              <select className={cn(inputCls, "mt-1.5")} value={device} onChange={(e) => setDevice(e.target.value)}>
                <option value="">{t(`${k}.ports.later`)}</option>
                {approved.map(({ node, child }) => (
                  <option key={child.id} value={child.id}>
                    {[child.name, node.name, child.location, child.facing && t(`${k}.ports.facing.${child.facing}`)].filter(Boolean).join(" · ")}
                  </option>
                ))}
              </select>
            </label>
            <button
              type="button"
              className={outlineBtn}
              disabled={busy}
              onClick={async () => {
                const out = await call<PairingCode>("/admin/devices/pairing-codes", "POST");
                if (out) setCode(out);
              }}
            >
              <Plus className="h-4 w-4" aria-hidden />
              {t(`${k}.ports.add_and_pair`)}
            </button>
          </div>
          {company
            .filter((n) => n.approval_state === "pending")
            .map((node) => (
              <div key={node.id}>
                <p className="text-sm font-medium">{node.name}</p>
                <PendingApproval node={node} busy={busy} t={t} call={call} />
              </div>
            ))}
          {children
            .filter((x) => x.node.approval_state === "approved" && x.child.approval_state !== "approved")
            .map((x) => (
              <div key={x.child.id} className="flex flex-wrap items-center gap-2 text-sm">
                <span className="min-w-0 flex-1 truncate">
                  {x.child.name} <span className="text-muted-foreground">· {x.node.name}</span>
                </span>
                <button type="button" className={outlineBtn} disabled={busy} onClick={() => setApproving(x)}>
                  {t(`${k}.child.approve`)}
                </button>
              </div>
            ))}
        </div>
      )}

      {speechKind && (
        <SpeechFields
          kind={speechKind}
          value={{ ...speech, mode }}
          onChange={(next) => {
            setSpeech(next);
            setSpeechTouched(true);
          }}
          canOwn={canOwn}
          userProvided={by === "user"}
          defaults={speechDefaults?.[speechKind]}
          testPath={`${base}/speech-test`}
          port={port?.name}
        />
      )}

      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={required} onChange={(e) => setRequired(e.target.checked)} />
        {t(`${k}.ports.required`)}
      </label>
      <div className="grid gap-4 sm:grid-cols-2">
        <label className="block text-sm font-medium">
          {t(`${k}.ports.consent_min`)}
          <select className={cn(inputCls, "mt-1.5")} value={consent} onChange={(e) => setConsent(e.target.value)}>
            <option value="">{t(`${k}.ports.device_policy`)}</option>
            {CONSENT_POLICIES.map((p) => (
              <option key={p} value={p}>
                {t(`${k}.consent.${p}`)}
              </option>
            ))}
          </select>
        </label>
        <label className="block text-sm font-medium">
          {t(`${k}.ports.description`)}
          <input className={cn(inputCls, "mt-1.5")} value={description} onChange={(e) => setDescription(e.target.value)} maxLength={200} />
        </label>
      </div>

      <div className="flex justify-end gap-2">
        <button type="button" className={ghostBtn} onClick={onClose}>
          {t(`${k}.cancel`)}
        </button>
        <button type="button" className={solidBtn} disabled={busy || !name.trim()} onClick={save}>
          {t(`${k}.ports.save`)}
        </button>
      </div>

      {code && <PairingDialog code={code} t={t} onClose={() => setCode(null)} />}
      {approving && (
        <ChildDialog
          child={approving.child}
          busy={busy}
          t={t}
          onClose={() => setApproving(null)}
          onSubmit={async (body) => {
            const out = await call<Child>(`/admin/devices/${approving.node.id}/children/${approving.child.id}/approve`, "POST", body, "child_approved");
            if (out) {
              setDevice(approving.child.id);
              setApproving(null);
            }
          }}
        />
      )}
    </div>
  );
}
