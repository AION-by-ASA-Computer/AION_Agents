"use client";

/**
 * Small dialog that changes the groups of one account (used by the Service
 * accounts page). An account inherits all its permissions from its groups
 * and must keep at least one. Saves with `PUT /admin/users/{id}/groups`
 * (replace semantics) and reports group errors in plain words.
 */

import { useState } from "react";
import { Loader2 } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { Dialog } from "@/components/profiles/Dialog";
import { ghostBtn, solidBtn } from "@/components/ui/classes";
import { GroupPicker } from "./GroupPicker";
import { ensureOk, groupErrorMessage, k, type Group, type T } from "./shared";

/**
 * @param initial  current group ids of the account
 * @param onSaved  called after a successful save (the page reloads its list)
 * @param onError  shows a failure message in the page toast
 */
export function UserGroupsDialog({
  userId,
  name,
  groups,
  initial,
  t,
  onSaved,
  onError,
  onClose,
}: {
  userId: string;
  name: string;
  groups: Group[];
  initial: string[];
  t: T;
  onSaved: () => void;
  onError: (message: string) => void;
  onClose: () => void;
}) {
  const [selected, setSelected] = useState<string[]>(initial);
  const [busy, setBusy] = useState(false);

  const save = async () => {
    setBusy(true);
    try {
      const res = await apiFetch(`${apiBase()}/admin/users/${encodeURIComponent(userId)}/groups`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ group_ids: selected }),
      });
      await ensureOk(res);
      onSaved();
    } catch (err) {
      onError(groupErrorMessage(t, err) ?? (err instanceof Error ? err.message : String(err)));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog title={t(`${k}.user_groups.title`, { name })} closeLabel={t(`${k}.user_groups.cancel`)} onClose={() => !busy && onClose()} className="max-w-lg">
      <div className="flex flex-col gap-4">
        <GroupPicker groups={groups} value={selected} onChange={setSelected} invalid={selected.length === 0} t={t} />
        {selected.length === 0 && <p className="text-xs text-destructive">{t(`${k}.errors.group_pick`)}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" className={ghostBtn} onClick={onClose}>
            {t(`${k}.user_groups.cancel`)}
          </button>
          <button type="button" className={solidBtn} disabled={busy || selected.length === 0} onClick={() => void save()}>
            {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />}
            {busy ? t(`${k}.user_groups.saving`) : t(`${k}.user_groups.save`)}
          </button>
        </div>
      </div>
    </Dialog>
  );
}
