"use client";

/**
 * Access rules of one user group: for every profile, skill, MCP server,
 * native tool group, admin-panel permission and chat-ui feature, Vietato /
 * Nessuno / Concesso (`RulesTabs`). The Groups tab of the Users page persists the result with
 * `PUT /admin/groups/{id}/rules`; only the edited types are sent, so a type
 * the admin did not touch is never rewritten.
 */

import { useMemo, useState } from "react";
import { Loader2, ShieldCheck } from "lucide-react";
import { cn } from "@/lib/cn";
import { Dialog } from "@/components/profiles/Dialog";
import { ghostBtn, solidBtn } from "@/components/ui/classes";
import { RulesTabs } from "./RulesTabs";
import { k, rulesPayload, type Catalog, type GroupRules, type ResourceType, type RuleState, type StoredRule, type T } from "./shared";

/**
 * Number of objects whose rule differs between two rule sets (added, removed
 * or flipped), shown in the footer as the size of the pending save.
 */
function countChanges(a: GroupRules, b: GroupRules): number {
  let n = 0;
  for (const rt of new Set([...Object.keys(a), ...Object.keys(b)]) as Set<ResourceType>) {
    const x = a[rt] ?? {};
    const y = b[rt] ?? {};
    for (const id of new Set([...Object.keys(x), ...Object.keys(y)])) if (x[id] !== y[id]) n++;
  }
  return n;
}

/**
 * @param onSave   receives the request body `rules` (`{type: {allow, deny} | null}`)
 * @param readOnly the caller lacks the "groups" permission or the group is their own
 *                 (locked): rules are only shown
 */
export function GroupRulesDialog({
  groupName,
  catalog,
  initialRules,
  busy,
  readOnly = false,
  t,
  onSave,
  onClose,
}: {
  groupName: string;
  catalog: Catalog;
  initialRules: GroupRules;
  busy: boolean;
  readOnly?: boolean;
  t: T;
  onSave: (rules: Record<string, StoredRule | null>) => void;
  onClose: () => void;
}) {
  const [rules, setRules] = useState<GroupRules>(initialRules);
  const [edited, setEdited] = useState<Set<ResourceType>>(new Set());
  const changes = useMemo(() => countChanges(initialRules, rules), [initialRules, rules]);

  /** Applies one row change or a bulk action and marks the type as edited. */
  const setStates = (rt: ResourceType, ids: string[], state: RuleState) => {
    setRules((r) => {
      const next = { ...r[rt] };
      for (const id of ids) {
        if (state === "none") delete next[id];
        else next[id] = state;
      }
      return { ...r, [rt]: next };
    });
    setEdited((s) => new Set(s).add(rt));
  };

  return (
    <Dialog
      title={t(`${k}.rules.title`, { name: groupName })}
      closeLabel={t(`${k}.rules.cancel`)}
      onClose={onClose}
      className="max-w-4xl"
      fill
      icon={<ShieldCheck />}
      description={t(`${k}.editor.deny_wins`)}
    >
      {/* Only the rule list inside RulesTabs scrolls; tabs, filters and buttons stay put. */}
      <div className="flex min-h-0 flex-1 flex-col gap-4">
        <RulesTabs rules={rules} onSet={setStates} catalog={catalog} readOnly={readOnly} t={t} />
        <div className="-mx-6 -mb-2 flex shrink-0 items-center gap-3 border-t border-border/60 px-6 pt-4">
          {!readOnly && (
            // Size of the pending save; live so screen readers hear it change.
            <span aria-live="polite" className={cn("inline-flex items-center gap-2 text-xs transition-colors duration-200", changes ? "font-medium text-foreground" : "text-muted-foreground")}>
              <span aria-hidden className="relative flex h-2 w-2">
                {changes > 0 && <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-warning opacity-60 motion-reduce:hidden" />}
                <span className={cn("relative inline-flex h-2 w-2 rounded-full transition-colors duration-200", changes ? "bg-warning" : "bg-border")} />
              </span>
              {changes ? t(`${k}.rules.changes_${changes === 1 ? "one" : "other"}`, { count: changes }) : t(`${k}.rules.no_changes`)}
            </span>
          )}
          <div className="ml-auto flex gap-2">
            <button type="button" className={ghostBtn} onClick={onClose}>
              {t(`${k}.rules.${readOnly ? "close" : "cancel"}`)}
            </button>
            {!readOnly && (
              <button type="button" className={solidBtn} disabled={busy || edited.size === 0 || changes === 0} onClick={() => onSave(rulesPayload(rules, edited, catalog))}>
                {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />}
                {busy ? t(`${k}.rules.saving`) : t(`${k}.rules.save`)}
              </button>
            )}
          </div>
        </div>
      </div>
    </Dialog>
  );
}
