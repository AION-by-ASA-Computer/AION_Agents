"use client";

/**
 * "Membri" of a project workspace (PLAN_projects.md phase 2), shown in the
 * "Membri" tab of the project side panel. Everyone sees the members; the
 * owner invites (`InviteMembersMenu`) and removes; a member can leave. Every
 * write is re-checked by the backend (`403 project_owner_only`).
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { Crown, LogOut, UserMinus, Users } from "lucide-react";

import { ModalShell } from "@/components/my-profiles/ModalShell";
import {
  listMembers,
  removeMember,
  type Project,
  type ProjectMember,
} from "@/lib/api/projects";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { cn } from "@/lib/cn";
import { useT } from "@/lib/i18n/use-t";
import { InviteMembersMenu } from "./InviteMembersMenu";
import {
  iconBtn,
  PersonAvatar,
  secondaryBtn,
  SectionHeading,
  sectionCls,
} from "./project-ui";

/**
 * Members of the project: list for everyone; multi-invite and remove for the
 * owner (`project.can_manage`); members can leave.
 *
 * `variant="panel"`: no card frame, for the "Membri" tab of the project side
 * panel (`ProjectSidePanel`).
 */
export function MembersSection({
  project,
  onMembersChanged,
  onLeft,
  variant = "card",
}: {
  project: Project;
  /** After an invite / removal (e.g. to refresh the header member count). */
  onMembersChanged: () => void;
  /** After the caller left the project. */
  onLeft: () => void;
  variant?: "card" | "panel";
}) {
  const t = useT();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const [members, setMembers] = useState<ProjectMember[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirmLeave, setConfirmLeave] = useState(false);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setMembers(await listMembers(userId, project.slug, token));
    } catch (err) {
      setMembers([]);
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [userId, token, project.slug]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount / project change
    void load();
  }, [load]);

  const refresh = async () => {
    await load();
    onMembersChanged();
  };

  const remove = async (memberId: string) => {
    setError(null);
    try {
      await removeMember(userId, project.slug, memberId, token);
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const leave = async () => {
    const me = members?.find((m) => m.is_me);
    if (!me) return;
    setBusy(true);
    try {
      await removeMember(userId, project.slug, me.user_id, token);
      onLeft();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
      setConfirmLeave(false);
    }
  };

  // Owner first, then the others alphabetically.
  const sorted = useMemo(
    () =>
      [...(members ?? [])].sort((a, b) =>
        a.is_owner !== b.is_owner
          ? a.is_owner
            ? -1
            : 1
          : (a.display_name || a.identifier).localeCompare(
              b.display_name || b.identifier,
            ),
      ),
    [members],
  );
  const me = members?.find((m) => m.is_me);

  return (
    <section className={variant === "card" ? sectionCls : undefined}>
      <SectionHeading
        icon={<Users className="h-4 w-4" aria-hidden />}
        title={t("projects_ws.members")}
        count={members?.length}
        action={
          project.can_manage ? (
            <InviteMembersMenu slug={project.slug} onAdded={refresh} />
          ) : null
        }
      />
      {members === null ? (
        <p className="px-5 pb-5 text-xs text-muted-foreground">
          {t("projects_ws.loading")}
        </p>
      ) : (
        <ul className="px-2 pb-2">
          {sorted.map((m) => {
            const name = m.display_name || m.identifier;
            return (
              <li
                key={m.user_id}
                className="group flex items-center gap-3 rounded-xl px-3 py-2 hover:bg-muted/40 dark:hover:bg-zinc-800/30"
              >
                <PersonAvatar name={name} highlight={m.is_owner} />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-sm font-medium text-foreground">
                    {name}
                    {m.is_me ? (
                      <span className="ml-1 font-normal text-muted-foreground">
                        ({t("projects_ws.you")})
                      </span>
                    ) : null}
                  </p>
                  <p className="truncate text-[11px] text-muted-foreground">
                    {m.identifier}
                  </p>
                </div>
                {m.is_owner ? (
                  <span
                    title={t("projects_ws.role_owner")}
                    className="inline-flex shrink-0 items-center gap-1 rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] font-semibold text-amber-800 dark:text-amber-300"
                  >
                    <Crown className="h-3 w-3" aria-hidden />
                    {t("projects_ws.role_owner")}
                  </span>
                ) : project.can_manage && !m.is_me ? (
                  <button
                    type="button"
                    className={cn(
                      iconBtn,
                      "h-8 w-8 opacity-100 hover:text-destructive sm:opacity-0 sm:group-hover:opacity-100 sm:focus-visible:opacity-100",
                    )}
                    title={t("projects_ws.remove_member")}
                    aria-label={`${t("projects_ws.remove_member")}: ${name}`}
                    onClick={() => void remove(m.user_id)}
                  >
                    <UserMinus className="h-4 w-4" aria-hidden />
                  </button>
                ) : null}
              </li>
            );
          })}
        </ul>
      )}
      {error ? (
        <p className="px-5 pb-3 text-xs text-destructive">{error}</p>
      ) : null}
      {me && !me.is_owner ? (
        <div className="border-t border-border/60 px-5 py-3 dark:border-white/10">
          <button
            type="button"
            className="focus-ring inline-flex cursor-pointer items-center gap-1.5 rounded-lg text-xs font-medium text-muted-foreground transition hover:text-destructive"
            onClick={() => setConfirmLeave(true)}
          >
            <LogOut className="h-3.5 w-3.5" aria-hidden />
            {t("projects_ws.leave")}
          </button>
        </div>
      ) : null}
      {confirmLeave ? (
        <ModalShell
          danger
          icon={<LogOut className="h-5 w-5" aria-hidden />}
          title={t("projects_ws.leave_title")}
          subtitle={project.name}
          closeLabel={t("btn.cancel")}
          onClose={() => setConfirmLeave(false)}
          footer={
            <>
              <button
                type="button"
                className={secondaryBtn}
                onClick={() => setConfirmLeave(false)}
              >
                {t("btn.cancel")}
              </button>
              <button
                type="button"
                disabled={busy}
                className="focus-ring inline-flex cursor-pointer items-center gap-1.5 rounded-xl bg-destructive px-4 py-2 text-xs font-semibold text-white transition hover:brightness-110 disabled:opacity-50 sm:text-sm"
                onClick={() => void leave()}
              >
                <LogOut className="h-3.5 w-3.5" aria-hidden />
                {t("projects_ws.leave")}
              </button>
            </>
          }
        >
          <p className="text-sm text-muted-foreground">
            {t("projects_ws.leave_body")}
          </p>
        </ModalShell>
      ) : null}
    </section>
  );
}
