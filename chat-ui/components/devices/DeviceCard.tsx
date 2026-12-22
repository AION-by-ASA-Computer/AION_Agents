"use client";

/**
 * One paired device: its state, the confirmation step while it is pending, and,
 * under "Advanced", the list of its parts with approve / change / disable.
 */

import { useState } from "react";
import { Camera, Loader2, Mic, Monitor, Pencil, Smartphone, Trash2, Volume2, Cpu } from "lucide-react";

import { Advanced } from "@/components/devices/Advanced";
import { useConsentLine, useDeviceNames } from "@/components/devices/shared";
import { Badge, dangerBtn, Field, Group, inputCls, Note, outlineBtn, RowList, Row, solidBtn } from "@/components/settings/ui";
import type { ChildDevice, DeviceNode } from "@/lib/devices/api";
import { childOnline, confirmationDigits, needsConsent } from "@/lib/devices/model";
import { getLocale } from "@/lib/i18n/i18n-store";
import { useT } from "@/lib/i18n/use-t";

const PART_ICONS = { camera: Camera, microphone: Mic, speaker: Volume2, display: Monitor } as const;

function PartIcon({ kind }: { kind: string }) {
  const Icon = PART_ICONS[kind as keyof typeof PART_ICONS] ?? Cpu;
  return <Icon className="h-4 w-4 shrink-0 text-muted-foreground" aria-hidden />;
}

function ApproveNode({
  busy,
  error,
  onApprove,
}: {
  busy: boolean;
  error: string | null;
  onApprove: (code: string) => void;
}) {
  const t = useT();
  const [code, setCode] = useState("");
  return (
    <form
      className="space-y-3 px-5 py-4"
      onSubmit={(e) => {
        e.preventDefault();
        onApprove(code);
      }}
    >
      {/* The number is deliberately not shown here: reading it on the device is the check. */}
      <Field label={t("devicesPage.confirm.label")} hint={t("devicesPage.confirm.hint")}>
        <input
          className={`${inputCls} max-w-48 font-mono tracking-[0.3em]`}
          value={code}
          onChange={(e) => setCode(confirmationDigits(e.target.value))}
          inputMode="numeric"
          autoComplete="off"
          aria-invalid={error ? true : undefined}
        />
      </Field>
      {error ? <Note tone="error">{error}</Note> : null}
      <button type="submit" className={solidBtn} disabled={busy || code.length !== 6}>
        {busy ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : null}
        {t("devicesPage.confirm.submit")}
      </button>
    </form>
  );
}

export function DeviceCard({
  node,
  busy,
  approveError,
  canChange,
  onApproveNode,
  onRename,
  onRevoke,
  onEditChild,
  onDisableChild,
}: {
  node: DeviceNode;
  busy: boolean;
  approveError: string | null;
  /** False while the administrator has devices turned off: only removing works. */
  canChange: boolean;
  onApproveNode: (code: string) => void;
  onRename: () => void;
  onRevoke: () => void;
  onEditChild: (child: ChildDevice) => void;
  onDisableChild: (child: ChildDevice) => void;
}) {
  const t = useT();
  const names = useDeviceNames();
  const consentLine = useConsentLine();
  const pending = node.approval_state === "pending";
  const lastSeen = node.last_seen_at ? new Date(node.last_seen_at).toLocaleString(getLocale()) : null;

  return (
    <Group>
      <div className="flex flex-wrap items-start gap-x-4 gap-y-3 bg-secondary/60 px-5 py-3.5">
        <Smartphone className="mt-1 h-5 w-5 shrink-0 text-muted-foreground" aria-hidden />
        <div className="min-w-0 flex-1 basis-40">
          <h3 className="break-words text-base font-semibold">{node.name}</h3>
          <p className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
            {pending ? (
              <Badge tone="warning">{t("devicesPage.status.pending")}</Badge>
            ) : node.online ? (
              <Badge tone="success">{t("devicesPage.status.online")}</Badge>
            ) : (
              <Badge>{t("devicesPage.status.offline")}</Badge>
            )}
            {node.location ? <span>{node.location}</span> : null}
            {!node.online && lastSeen ? <span>{t("devicesPage.last_seen", { time: lastSeen })}</span> : null}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <button type="button" className={outlineBtn} onClick={onRename} disabled={!canChange}>
            <Pencil className="h-3.5 w-3.5" aria-hidden />
            {t("btn.rename")}
          </button>
          <button type="button" className={dangerBtn} onClick={onRevoke}>
            <Trash2 className="h-3.5 w-3.5" aria-hidden />
            {t("devicesPage.revoke.action")}
          </button>
        </div>
      </div>
      {pending ? (
        <div className="border-t border-border">
          <ApproveNode busy={busy} error={approveError} onApprove={onApproveNode} />
        </div>
      ) : node.children.length === 0 ? (
        <p className="border-t border-border px-5 py-4 text-sm text-muted-foreground">{t("devicesPage.part.none")}</p>
      ) : (
        <Advanced
          className="border-t border-border"
          hint={node.children.map((child) => child.name).join(", ")}
        >
          <div className="border-t border-border">
            <RowList>
              {node.children.map((child) => {
                const approved = child.approval_state === "approved";
                const granted = [
                  ...child.granted_capabilities.map(names.capability),
                  ...child.granted_events.map(names.event),
                ];
                return (
                  <Row
                    key={child.id}
                    label={
                      <span className="flex flex-wrap items-center gap-2">
                        <PartIcon kind={child.class} />
                        <span className="break-words">{child.name}</span>
                        {approved ? (
                          <Badge tone={childOnline(node, child) ? "success" : child.state === "error" ? "danger" : "neutral"}>
                            {t(
                              childOnline(node, child)
                                ? "devicesPage.status.online"
                                : child.state === "error"
                                  ? "devicesPage.status.error"
                                  : "devicesPage.status.offline",
                            )}
                          </Badge>
                        ) : (
                          <Badge tone={child.approval_state === "pending" ? "warning" : "neutral"}>
                            {t(`devicesPage.status.${child.approval_state}`)}
                          </Badge>
                        )}
                      </span>
                    }
                    description={
                      approved
                        ? [
                            needsConsent(child.granted_capabilities)
                              ? child.effective_consent
                                ? consentLine(child.effective_consent)
                                : t(`devicesPage.consent.${child.consent_policy}`)
                              : null,
                            granted.join(", ") || t("devicesPage.part.status_only"),
                          ]
                            .filter(Boolean)
                            .join(" · ")
                        : undefined
                    }
                  >
                    <div className="flex flex-wrap gap-2">
                      <button
                        type="button"
                        className={approved ? outlineBtn : solidBtn}
                        onClick={() => onEditChild(child)}
                        disabled={!canChange}
                        aria-label={`${t(approved ? "devicesPage.part.change" : "devicesPage.approve")}: ${child.name}`}
                      >
                        {t(approved ? "devicesPage.part.change" : "devicesPage.approve")}
                      </button>
                      {approved ? (
                        <button
                          type="button"
                          className={outlineBtn}
                          onClick={() => onDisableChild(child)}
                          disabled={busy}
                          aria-label={`${t("devicesPage.part.disable")}: ${child.name}`}
                        >
                          {t("devicesPage.part.disable")}
                        </button>
                      ) : null}
                    </div>
                  </Row>
                );
              })}
            </RowList>
          </div>
        </Advanced>
      )}
    </Group>
  );
}
