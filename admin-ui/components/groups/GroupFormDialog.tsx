"use client";

/**
 * Create / edit form of a user group: name, description, the "default group"
 * flag (new accounts join it; only one group per tenant, so turning it on here
 * moves the star away from the current default, which the form says), and the
 * "members can edit this group" flag (anti-escalation: off by default, so a
 * member holding the "groups" permission cannot grant themself permissions through
 * their own group).
 *
 * The group slug is an internal machine name: the backend derives it from the
 * name at creation (`POST /admin/groups` without `slug`) and it is never
 * shown or edited here. The dialog collects the values; the Groups page calls
 * `POST /admin/groups` or `PATCH /admin/groups/{id}` and may pass back an
 * error message (`formError`).
 */

import { useState } from "react";
import { Loader2, Star } from "lucide-react";
import { Dialog } from "@/components/profiles/Dialog";
import { Switch } from "@/components/settings/ui";
import { ghostBtn, inputCls, solidBtn } from "@/components/ui/classes";
import { k, type Group, type T } from "./shared";

export type GroupFormValues = { name: string; description: string; membersCanEdit: boolean; isDefault: boolean };

export function GroupFormDialog({
  group,
  currentDefault,
  busy,
  formError,
  t,
  onSubmit,
  onClose,
}: {
  /** `null` = create. */
  group: Group | null;
  /** Name of the current default group, when it is another group (shown as "replaces ..."). */
  currentDefault?: string;
  busy: boolean;
  formError?: string;
  t: T;
  onSubmit: (v: GroupFormValues) => void;
  onClose: () => void;
}) {
  const [name, setName] = useState(group?.name ?? "");
  const [description, setDescription] = useState(group?.description ?? "");
  const [membersCanEdit, setMembersCanEdit] = useState(!!group?.members_can_edit);
  const [isDefault, setIsDefault] = useState(!!group?.is_default);
  const canSave = name.trim().length > 0 && !busy;

  return (
    <Dialog title={t(`${k}.form.${group ? "edit_title" : "create_title"}`)} closeLabel={t(`${k}.form.cancel`)} onClose={onClose}>
      <form
        className="flex flex-col gap-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (canSave) onSubmit({ name: name.trim(), description: description.trim(), membersCanEdit, isDefault });
        }}
      >
        <label className="flex flex-col gap-1.5 text-sm">
          <span className="font-medium">{t(`${k}.form.name`)}</span>
          <input className={inputCls} value={name} maxLength={128} autoFocus onChange={(e) => setName(e.target.value)} placeholder={t(`${k}.form.name_placeholder`)} />
        </label>
        <label className="flex flex-col gap-1.5 text-sm">
          <span className="font-medium">{t(`${k}.form.description`)}</span>
          <textarea className={`${inputCls} min-h-[5rem] resize-y`} value={description} maxLength={2000} onChange={(e) => setDescription(e.target.value)} />
        </label>
        {/* Same tint as the default group's row in the list, so the flag and its effect read as one thing. */}
        <div className={`flex items-start justify-between gap-4 rounded-xl border px-3 py-2.5 transition-colors ${isDefault ? "border-warning/30 bg-warning/[0.06]" : "border-border"}`}>
          <div className="min-w-0">
            <p className="flex items-center gap-1.5 text-sm font-medium">
              <Star className={`h-3.5 w-3.5 ${isDefault ? "fill-warning text-warning" : "text-muted-foreground"}`} aria-hidden />
              {t(`${k}.form.is_default`)}
            </p>
            <p className="mt-0.5 text-xs text-muted-foreground">{t(`${k}.form.is_default_hint`)}</p>
            {isDefault && !group?.is_default && currentDefault && <p className="mt-1 text-xs text-warning">{t(`${k}.form.is_default_replaces`, { name: currentDefault })}</p>}
          </div>
          <Switch checked={isDefault} onChange={setIsDefault} label={t(`${k}.form.is_default`)} />
        </div>
        <div className="flex items-start justify-between gap-4 rounded-xl border border-border px-3 py-2.5">
          <div className="min-w-0">
            <p className="text-sm font-medium">{t(`${k}.form.members_can_edit`)}</p>
            <p className="mt-0.5 text-xs text-muted-foreground">{t(`${k}.form.members_can_edit_hint`)}</p>
          </div>
          <Switch checked={membersCanEdit} onChange={setMembersCanEdit} label={t(`${k}.form.members_can_edit`)} />
        </div>
        {formError && <p className="text-xs text-destructive">{formError}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" className={ghostBtn} onClick={onClose}>
            {t(`${k}.form.cancel`)}
          </button>
          <button type="submit" className={solidBtn} disabled={!canSave}>
            {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />}
            {busy ? t(`${k}.form.saving`) : t(`${k}.form.save`)}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
