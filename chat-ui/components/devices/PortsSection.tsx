"use client";

/**
 * "Connections" (advanced): which of the person's approved device parts each
 * agent may use. Only agents with ports for people's devices are offered, with
 * their own port names; a part fits a port of its kind.
 */

import { useConsentLine } from "@/components/devices/shared";
import { useState } from "react";
import { Loader2, Unplug } from "lucide-react";

import { Select } from "@/components/settings/Select";
import { Badge, FieldGrid, Group, Note, outlineBtn, Row, RowList, solidBtn } from "@/components/settings/ui";
import type { ConsentPolicy, DeviceAgent, DeviceNode, DevicePort } from "@/lib/devices/api";
import {
  connectableChildren,
  effectivePolicy,
  findPort,
  needsConsent,
  portPolicyOptions,
} from "@/lib/devices/model";
import { useT } from "@/lib/i18n/use-t";

/** Select value meaning "no stricter rule for this connection". */
const INHERIT = "inherit";

export function PortsSection({
  nodes,
  ports,
  agents,
  busy,
  canChange,
  onConnect,
  onDisconnect,
}: {
  nodes: DeviceNode[];
  ports: DevicePort[];
  agents: DeviceAgent[];
  busy: boolean;
  canChange: boolean;
  onConnect: (agent: string, port: string, deviceId: string, policy?: ConsentPolicy) => Promise<boolean>;
  onDisconnect: (port: DevicePort) => void;
}) {
  const t = useT();
  const parts = connectableChildren(nodes);
  const consentLine = useConsentLine();
  const [agent, setAgent] = useState("");
  const [portName, setPortName] = useState("");
  const [deviceId, setDeviceId] = useState("");
  const [policy, setPolicy] = useState<ConsentPolicy | typeof INHERIT>(INHERIT);

  const target = agents.find((a) => a.slug === agent);
  const need = target?.ports.find((p) => p.name === portName);
  // Only parts of the port's kind fit it; the Gateway refuses the others.
  const fitting = parts.filter((p) => !need || p.child.class === need.kind);
  const part = fitting.find((p) => p.child.id === deviceId);
  const captures = !!part && needsConsent(part.child.granted_capabilities);
  const stricter = captures ? portPolicyOptions(part.child.consent_policy) : [];
  // A choice made for another device may no longer be stricter than this one.
  const chosen = policy !== INHERIT && stricter.includes(policy) ? policy : INHERIT;
  const name = need?.name ?? "";
  const replaces = name ? findPort(ports, agent, name) : undefined;
  const agentName = (slug: string) => agents.find((a) => a.slug === slug)?.name ?? slug;

  return (
    <Group title={t("devicesPage.ports.title")} description={t("devicesPage.ports.description")}>
      {ports.length > 0 ? (
        <RowList>
          {ports.map((p) => {
            const target = parts.find((x) => x.child.id === p.device_id)?.child;
            const consent =
              target && needsConsent(target.granted_capabilities)
                ? effectivePolicy(target.consent_policy, p.consent_policy)
                : null;
            return (
              <Row
                key={`${p.profile_slug}/${p.port}`}
                label={
                  <span className="flex flex-wrap items-center gap-2 break-words">
                    <span>
                      {agentName(p.profile_slug)} · <span className="font-mono">{p.port}</span>
                    </span>
                    {/* The connection stays, but the agent cannot use a part that is not approved. */}
                    {target ? null : <Badge tone="warning">{t("devicesPage.ports.inactive")}</Badge>}
                  </span>
                }
                description={`${p.node_name} / ${p.device_name}${
                  consent ? ` · ${p.effective_consent ? consentLine(p.effective_consent) : t(`devicesPage.consent.${consent}`)}` : ""
                }`}
              >
                <button
                  type="button"
                  className={outlineBtn}
                  onClick={() => onDisconnect(p)}
                  disabled={busy}
                  aria-label={`${t("devicesPage.ports.disconnect")}: ${agentName(p.profile_slug)} · ${p.port}`}
                >
                  <Unplug className="h-3.5 w-3.5" aria-hidden />
                  {t("devicesPage.ports.disconnect")}
                </button>
              </Row>
            );
          })}
        </RowList>
      ) : (
        <p className="px-5 py-4 text-sm text-muted-foreground">{t("devicesPage.ports.empty")}</p>
      )}
      {parts.length === 0 ? (
        <p className="border-t border-border px-5 py-4 text-sm text-muted-foreground">
          {t("devicesPage.ports.need_part")}
        </p>
      ) : (
        <form
          className="border-t border-border"
          onSubmit={(e) => {
            e.preventDefault();
            if (!agent || !name || !part) return;
            void onConnect(agent, name, deviceId, chosen === INHERIT ? undefined : chosen).then((ok) => {
              if (ok) setPortName("");
            });
          }}
        >
          <FieldGrid>
            <div className="flex min-w-0 flex-col gap-1.5">
              <span className="text-sm font-medium">{t("devicesPage.ports.agent")}</span>
              <Select
                aria-label={t("devicesPage.ports.agent")}
                value={agent}
                onChange={(next) => {
                  setAgent(next);
                  setPortName("");
                }}
                placeholder={t("devicesPage.ports.choose")}
                options={agents.map((a) => ({ value: a.slug, label: a.name }))}
              />
            </div>
            <div className="flex min-w-0 flex-col gap-1.5">
              <span className="text-sm font-medium">{t("devicesPage.ports.name")}</span>
              <Select
                aria-label={t("devicesPage.ports.name")}
                value={portName}
                onChange={setPortName}
                disabled={!target}
                placeholder={t("devicesPage.ports.choose")}
                options={(target?.ports ?? []).map((p) => ({
                  value: p.name,
                  label: `${p.name} (${t(`devicesPage.setup.kind.${p.kind}`)})`,
                }))}
              />
            </div>
            <div className="flex min-w-0 flex-col gap-1.5">
              <span className="text-sm font-medium">{t("devicesPage.ports.device")}</span>
              <Select
                aria-label={t("devicesPage.ports.device")}
                value={part ? deviceId : ""}
                onChange={setDeviceId}
                placeholder={t("devicesPage.ports.choose")}
                options={fitting.map((p) => ({ value: p.child.id, label: `${p.node.name} / ${p.child.name}` }))}
              />
            </div>
            <div className="flex min-w-0 flex-col gap-1.5">
              <span className="text-sm font-medium">{t("devicesPage.consent.label")}</span>
              <Select<ConsentPolicy | typeof INHERIT>
                aria-label={t("devicesPage.consent.label")}
                value={chosen}
                onChange={setPolicy}
                disabled={!captures}
                options={[
                  { value: INHERIT, label: t("devicesPage.ports.inherit") },
                  ...stricter.map((p) => ({ value: p, label: t(`devicesPage.consent.${p}`) })),
                ]}
              />
            </div>
          </FieldGrid>
          <div className="space-y-3 px-5 pb-5">
            {replaces ? (
              <Note tone="warn">
                {t("devicesPage.ports.replaces", { device: `${replaces.node_name} / ${replaces.device_name}` })}
              </Note>
            ) : null}
            <button type="submit" className={solidBtn} disabled={!canChange || busy || !name || !part}>
              {busy ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : null}
              {t("devicesPage.ports.connect")}
            </button>
          </div>
        </form>
      )}
    </Group>
  );
}
