"use client";

/**
 * Approval (or later change) of one part of a device: which capabilities and
 * events the person allows, and whether each capture must be confirmed on the
 * device. Saving sends the whole grant, replacing the previous one.
 */

import { useState } from "react";
import { Loader2 } from "lucide-react";

import { CheckList, useDeviceNames } from "@/components/devices/shared";
import { Select } from "@/components/settings/Select";
import { Dialog, Field, inputCls, Note, outlineBtn, solidBtn } from "@/components/settings/ui";
import type { ChildDevice, ConsentPolicy } from "@/lib/devices/api";
import { CONSENT_POLICIES, grantableCapabilities, initialGrant, needsConsent } from "@/lib/devices/model";
import { useT } from "@/lib/i18n/use-t";

export type ChildForm = {
  capabilities: string[];
  events: string[];
  consent_policy: ConsentPolicy;
  name: string;
  location: string;
};

export function ChildDialog({
  child,
  busy,
  error,
  onSave,
  onClose,
}: {
  child: ChildDevice;
  busy: boolean;
  error: string | null;
  onSave: (form: ChildForm) => void;
  onClose: () => void;
}) {
  const t = useT();
  const names = useDeviceNames();
  const [initial] = useState(() => initialGrant(child));
  const [capabilities, setCapabilities] = useState(initial.capabilities);
  const [events, setEvents] = useState(initial.events);
  const [consent, setConsent] = useState<ConsentPolicy>(initial.consent);
  const [name, setName] = useState(child.name);
  const [location, setLocation] = useState(child.location ?? "");

  return (
    <Dialog
      title={t(child.approval_state === "approved" ? "devicesPage.part.edit_title" : "devicesPage.part.approve_title", {
        name: child.name,
      })}
      description={t("devicesPage.part.description")}
      closeLabel={t("btn.close")}
      onClose={onClose}
    >
      <form
        className="mt-3 space-y-5"
        onSubmit={(e) => {
          e.preventDefault();
          onSave({ capabilities, events, consent_policy: consent, name, location });
        }}
      >
        <CheckList
          legend={t("devicesPage.part.capabilities")}
          options={grantableCapabilities(child)}
          selected={capabilities}
          onChange={setCapabilities}
          labelFor={names.capability}
        />
        <CheckList
          legend={t("devicesPage.part.events")}
          options={child.declared_events}
          selected={events}
          onChange={setEvents}
          labelFor={names.event}
        />
        {child.class === "camera" && child.declared_events.length > 0 ? (
          <p className="text-xs text-muted-foreground">{t("devicesPage.part.events_hint")}</p>
        ) : null}
        {needsConsent(grantableCapabilities(child)) ? (
          <div className="flex flex-col gap-1.5">
            <span className="text-sm font-medium">{t("devicesPage.consent.label")}</span>
            <Select<ConsentPolicy>
              aria-label={t("devicesPage.consent.label")}
              value={consent}
              onChange={setConsent}
              options={CONSENT_POLICIES.map((p) => ({
                value: p,
                label: t(`devicesPage.consent.${p}`),
                description: t(`devicesPage.consent.${p}_hint`),
              }))}
            />
            <p className="text-xs text-muted-foreground">{t(`devicesPage.consent.${consent}_hint`)}</p>
          </div>
        ) : null}
        <Field label={t("devicesPage.name")}>
          <input className={inputCls} value={name} maxLength={120} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Field label={t("devicesPage.location")}>
          <input className={inputCls} value={location} maxLength={120} onChange={(e) => setLocation(e.target.value)} />
        </Field>
        {error ? <Note tone="error">{error}</Note> : null}
        <div className="flex flex-wrap justify-end gap-2">
          <button type="button" className={outlineBtn} onClick={onClose}>
            {t("btn.cancel")}
          </button>
          <button type="submit" className={solidBtn} disabled={busy}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : null}
            {t(child.approval_state === "approved" ? "btn.save" : "devicesPage.approve")}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
