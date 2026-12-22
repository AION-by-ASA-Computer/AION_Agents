"use client";

/** One company node of the Devices page: approval, child devices, revocation. */

import { ShieldOff } from "lucide-react";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { ghostBtn, outlineBtn } from "@/components/ui/classes";
import { StatusBadge, formatDate } from "@/components/service-accounts/shared";
import { PendingApproval } from "@/components/devices/PendingApproval";
import { k, stateTone, type Call, type Child, type DeviceNode } from "@/components/devices/shared";

/** One node with its approval step and its child devices. */
export function NodeCard({
  node,
  busy,
  t,
  call,
  onRevoke,
  onApproveChild,
}: {
  node: DeviceNode;
  busy: boolean;
  t: ReturnType<typeof useT>;
  call: Call;
  onRevoke: () => void;
  onApproveChild: (child: Child) => void;
}) {
  return (
    <article className="rounded-2xl border border-border bg-card p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="min-w-0 truncate text-base font-semibold">{node.private ? t(`${k}.personal`, { owner: node.owner ?? "—" }) : node.name}</h2>
        <StatusBadge tone={stateTone[node.approval_state]} label={t(`${k}.state.${node.approval_state}`)} />
        <StatusBadge tone={node.online ? "success" : "muted"} label={t(`${k}.${node.online ? "online" : "offline"}`)} />
        <span className="ml-auto text-xs text-muted-foreground">
          {[node.class, node.platform, node.location].filter(Boolean).join(" · ")}
          {node.last_seen_at ? ` · ${t(`${k}.last_seen`, { when: formatDate(node.last_seen_at) })}` : ""}
        </span>
      </div>
      {node.private && <p className="mt-1 text-sm text-muted-foreground">{t(`${k}.personal_hint`, { count: node.children_count })}</p>}

      {!node.private && node.approval_state === "pending" && <PendingApproval node={node} busy={busy} t={t} call={call} />}

      <ul className="mt-3 divide-y divide-border/60">
        {node.children?.map((child) => (
          <li key={child.id} className="flex flex-wrap items-center gap-2 py-2">
            <div className="min-w-0 flex-1 basis-48">
              <p className="truncate text-sm font-medium">
                {child.name} <span className="font-normal text-muted-foreground">· {child.class}</span>
              </p>
              <p className="truncate text-xs text-muted-foreground">
                {child.approval_state === "approved"
                  ? [...child.granted_capabilities, ...child.granted_events].join(", ") || t(`${k}.nothing_granted`)
                  : [child.location, child.key].filter(Boolean).join(" · ")}
              </p>
              {/* Cameras approved before watching existed never get it by themselves. */}
              {child.approval_state === "approved" &&
                child.declared_capabilities.includes("camera.burst") &&
                !child.granted_capabilities.includes("camera.burst") && (
                  <p className="text-xs text-muted-foreground">{t(`${k}.child.can_watch`)}</p>
                )}
            </div>
            <StatusBadge tone={stateTone[child.approval_state]} label={t(`${k}.state.${child.approval_state}`)} />
            <button type="button" className={outlineBtn} disabled={busy || node.approval_state !== "approved"} onClick={() => onApproveChild(child)}>
              {t(`${k}.child.${child.approval_state === "approved" ? "edit" : "approve"}`)}
            </button>
            {child.approval_state === "approved" && (
              <button
                type="button"
                className={ghostBtn}
                disabled={busy}
                onClick={() => void call(`/admin/devices/${node.id}/children/${child.id}/disable`, "POST", undefined, "child_disabled")}
              >
                {t(`${k}.child.disable`)}
              </button>
            )}
          </li>
        ))}
      </ul>

      <div className="mt-2 flex justify-end">
        <button type="button" className={cn(ghostBtn, "hover:text-destructive")} disabled={busy} onClick={onRevoke}>
          <ShieldOff className="h-4 w-4" aria-hidden />
          {t(`${k}.revoke.cta`)}
        </button>
      </div>
    </article>
  );
}
