"use client";

/**
 * Admin page "Progetti" (admin permission `projects`, PLAN_projects.md phase 6).
 *
 * Supervision of the shared project workspaces of the tenant, backed by the
 * `/admin/projects*` API (`src/api/admin_projects.py`):
 *
 * - tab "Progetti": every project with owner, members, documents, storage,
 *   chats and last activity; a detail dialog to rename / describe it, add
 *   members (as member or project admin), promote / demote and remove them,
 *   transfer the ownership, moderate the shared project
 *   memory (hard delete of a note) and delete the whole project;
 * - tab "Impostazioni": the per-tenant limits (`/admin/project-settings`):
 *   document size / count, storage, pages, members, SOUL.md length and the
 *   allowed document types. Lowering a limit never touches existing data.
 *
 * Projects are optional: nobody is auto-joined. A member also needs the chat
 * permission **Progetti** (from a group) to open a project, which the page
 * recalls next to the member picker. The slug is derived by the backend from
 * the name and never changes (it names the project folder).
 */

import { useCallback, useEffect, useState } from "react";
import {
  Brain,
  Crown,
  Edit2,
  Eye,
  FileText,
  Folder,
  FolderPlus,
  Loader2,
  MessageSquare,
  Save,
  ShieldCheck,
  ShieldOff,
  Trash2,
  UserMinus,
  UserPlus,
  Users,
} from "lucide-react";
import { apiFetch } from "@/lib/api/headers";
import { apiBase } from "@/lib/api";
import { useT } from "@/lib/i18n/use-t";
import { cn } from "@/lib/cn";
import { PageToast, type ToastState } from "@/components/PageToast";
import { Dialog } from "@/components/profiles/Dialog";
import { Select } from "@/components/ui/Select";
import { DeleteDialog, nameSlot } from "@/components/ui/ConfirmDialogs";
import { dangerBtn, ghostBtn, inputCls, outlineBtn, solidBtn } from "@/components/ui/classes";
import { usePageCanWrite } from "@/lib/auth/admin-access";

/** A user as the API returns it (owner, member, invitable user). */
interface UserRef {
  user_id: string;
  identifier: string;
  display_name?: string | null;
  email?: string | null;
}

interface ProjectMember extends UserRef {
  /** One owner; admins co-manage the project in chat-ui; members use it. */
  role: "owner" | "admin" | "member";
  added_at?: string | null;
}

/** Row of `GET /admin/projects` (`_summaries`); `members` only in the detail. */
interface ProjectSummary {
  id: number;
  slug: string;
  name: string | null;
  description?: string | null;
  owner: UserRef | null;
  members_count: number;
  documents_count: number;
  storage_bytes: number;
  chats_count: number;
  created_at: string;
  updated_at?: string | null;
  last_activity_at?: string | null;
  archived_at?: string | null;
  members?: ProjectMember[];
}

/** Note of the shared project memory (`GET .../memory/notes`). */
interface ProjectNote {
  id: number;
  content: string;
  category?: string | null;
  created_at?: string | null;
  author?: string | null;
  author_name?: string | null;
}

/** Per-tenant limits (`GET /admin/project-settings`). */
interface ProjectLimits {
  max_document_mb: number;
  max_documents: number;
  max_storage_mb: number;
  max_pages: number;
  max_members: number;
  max_soul_chars: number;
  allowed_types: string[];
}

const LIMIT_FIELDS = [
  "max_document_mb",
  "max_documents",
  "max_storage_mb",
  "max_pages",
  "max_members",
  "max_soul_chars",
] as const;

type DetailTab = "overview" | "members" | "memory";

const projectUrl = (slug: string, rest = "") =>
  `${apiBase()}/admin/projects/${encodeURIComponent(slug)}${rest}`;

/** Readable label of a user: display name, else identifier. */
const userLabel = (u?: UserRef | null) => (u ? u.display_name || u.identifier : "—");

/** Stable hue for a user's avatar (same key, same colour). */
function hueOf(key: string): number {
  let h = 0;
  for (let i = 0; i < key.length; i++) h = (h * 31 + key.charCodeAt(i)) % 360;
  return h;
}

/** 1536 -> "1.5 KB" (binary units, like the chat-ui storage bar). */
function formatBytes(n: number): string {
  if (!n) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.min(units.length - 1, Math.floor(Math.log(n) / Math.log(1024)));
  const v = n / 1024 ** i;
  return `${v >= 10 || i === 0 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
}

function formatDate(iso?: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** Error text of a failed call: the API's `detail.code` when present. */
async function errorOf(res: Response): Promise<string> {
  const body = await res.json().catch(() => ({}));
  const detail = body?.detail;
  if (typeof detail === "string") return detail;
  if (detail?.code) return String(detail.code);
  return `HTTP ${res.status}`;
}

export default function ProjectsPage() {
  const t = useT();
  // Page governed by the `projects` admin permission (granted = full access).
  const canWrite = usePageCanWrite();
  const [toast, setToast] = useState<ToastState>(null);
  const show = useCallback((message: string, variant: "success" | "error" = "success") => {
    setToast({ message, variant });
  }, []);

  const [pageTab, setPageTab] = useState<"projects" | "settings">("projects");
  const [projects, setProjects] = useState<ProjectSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);

  // Detail dialog state.
  const [detail, setDetail] = useState<ProjectSummary | null>(null);
  const [detailTab, setDetailTab] = useState<DetailTab>("overview");
  const [editing, setEditing] = useState(false);
  const [editName, setEditName] = useState("");
  const [editDescription, setEditDescription] = useState("");
  const [invitable, setInvitable] = useState<UserRef[]>([]);
  const [pickedUser, setPickedUser] = useState("");
  // Project role given to the user being added (member or co-manager admin).
  const [pickedRole, setPickedRole] = useState<"member" | "admin">("member");
  const [notes, setNotes] = useState<ProjectNote[] | null>(null);

  // Create dialog and confirmations.
  const [creating, setCreating] = useState(false);
  const [createName, setCreateName] = useState("");
  const [createDescription, setCreateDescription] = useState("");
  const [toDelete, setToDelete] = useState<ProjectSummary | null>(null);
  const [memberToRemove, setMemberToRemove] = useState<ProjectMember | null>(null);
  const [newOwner, setNewOwner] = useState<ProjectMember | null>(null);

  const fetchProjects = useCallback(async () => {
    try {
      const res = await apiFetch(`${apiBase()}/admin/projects`);
      if (!res.ok) {
        show(t("admin_projects.load_error", { error: await errorOf(res) }), "error");
        return;
      }
      const data = await res.json();
      setProjects(Array.isArray(data) ? data : []);
    } catch (e) {
      show(t("admin_projects.load_error", { error: String(e) }), "error");
    } finally {
      setLoading(false);
    }
  }, [show, t]);

  useEffect(() => {
    // Fetch-on-mount (repo convention for data pages).
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void fetchProjects();
  }, [fetchProjects]);

  /** Reload the open project (members included) and the list. */
  const refreshDetail = useCallback(
    async (slug: string) => {
      const res = await apiFetch(projectUrl(slug));
      if (res.ok) setDetail(await res.json());
      void fetchProjects();
    },
    [fetchProjects],
  );

  const fetchInvitable = useCallback(async (slug: string) => {
    const res = await apiFetch(projectUrl(slug, "/invitable-users"));
    setInvitable(res.ok ? await res.json() : []);
  }, []);

  const fetchNotes = useCallback(async (slug: string) => {
    setNotes(null);
    const res = await apiFetch(projectUrl(slug, "/memory/notes"));
    setNotes(res.ok ? await res.json() : []);
  }, []);

  const openDetail = (p: ProjectSummary) => {
    setDetail(p);
    setDetailTab("overview");
    setEditing(false);
    setEditName(p.name || p.slug);
    setEditDescription(p.description || "");
    setPickedUser("");
    setPickedRole("member");
    setInvitable([]);
    setNotes(null);
    void refreshDetail(p.slug);
    if (canWrite) void fetchInvitable(p.slug);
  };

  const switchDetailTab = (tab: DetailTab) => {
    setDetailTab(tab);
    if (tab === "memory" && detail && notes === null) void fetchNotes(detail.slug);
  };

  /** Run one write call; on success toast `okMessage` and run `after`. */
  const write = async (
    url: string,
    init: RequestInit,
    okMessage: string,
    after?: () => void | Promise<void>,
  ) => {
    setBusy(true);
    try {
      const res = await apiFetch(url, {
        ...init,
        headers: init.body ? { "Content-Type": "application/json" } : undefined,
      });
      if (!res.ok) {
        show(await errorOf(res), "error");
        return false;
      }
      show(okMessage);
      await after?.();
      return true;
    } catch (e) {
      show(String(e), "error");
      return false;
    } finally {
      setBusy(false);
    }
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    const name = createName.trim();
    if (!name) return;
    // No slug and no owner: the backend derives the slug and makes the
    // calling admin the owner.
    const ok = await write(
      `${apiBase()}/admin/projects`,
      { method: "POST", body: JSON.stringify({ name, description: createDescription.trim() || null }) },
      t("admin_projects.created", { name }),
      fetchProjects,
    );
    if (ok) {
      setCreating(false);
      setCreateName("");
      setCreateDescription("");
    }
  };

  const handleEdit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!detail) return;
    const ok = await write(
      projectUrl(detail.slug),
      {
        method: "PATCH",
        body: JSON.stringify({ name: editName.trim(), description: editDescription.trim() }),
      },
      t("admin_projects.updated"),
      () => refreshDetail(detail.slug),
    );
    if (ok) setEditing(false);
  };

  const handleDelete = async () => {
    if (!toDelete) return;
    const ok = await write(
      projectUrl(toDelete.slug),
      { method: "DELETE" },
      t("admin_projects.deleted", { name: toDelete.name || toDelete.slug }),
      fetchProjects,
    );
    if (ok) {
      if (detail?.slug === toDelete.slug) setDetail(null);
      setToDelete(null);
    }
  };

  const handleAddMember = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!detail || !pickedUser) return;
    const ok = await write(
      projectUrl(detail.slug, "/members"),
      { method: "POST", body: JSON.stringify({ user_id: pickedUser, role: pickedRole }) },
      t("admin_projects.member_added"),
      async () => {
        await refreshDetail(detail.slug);
        await fetchInvitable(detail.slug);
      },
    );
    if (ok) {
      setPickedUser("");
      setPickedRole("member");
    }
  };

  /** Promote a member to project admin or demote an admin (never the owner). */
  const handleSetRole = async (m: ProjectMember, role: "member" | "admin") => {
    if (!detail) return;
    await write(
      projectUrl(detail.slug, `/members/${encodeURIComponent(m.user_id)}`),
      { method: "PATCH", body: JSON.stringify({ role }) },
      t("admin_projects.role_changed", { name: userLabel(m) }),
      () => refreshDetail(detail.slug),
    );
  };

  const handleRemoveMember = async () => {
    if (!detail || !memberToRemove) return;
    await write(
      projectUrl(detail.slug, `/members/${encodeURIComponent(memberToRemove.user_id)}`),
      { method: "DELETE" },
      t("admin_projects.member_removed", { name: userLabel(memberToRemove) }),
      async () => {
        await refreshDetail(detail.slug);
        await fetchInvitable(detail.slug);
      },
    );
    setMemberToRemove(null);
  };

  const handleTransfer = async () => {
    if (!detail || !newOwner) return;
    await write(
      projectUrl(detail.slug, "/owner"),
      { method: "POST", body: JSON.stringify({ user_id: newOwner.user_id }) },
      t("admin_projects.owner_changed", { name: userLabel(newOwner) }),
      () => refreshDetail(detail.slug),
    );
    setNewOwner(null);
  };

  const handleDeleteNote = async (note: ProjectNote) => {
    if (!detail) return;
    await write(
      projectUrl(detail.slug, `/memory/notes/${note.id}`),
      { method: "DELETE" },
      t("admin_projects.note_deleted"),
      () => setNotes((prev) => (prev ?? []).filter((n) => n.id !== note.id)),
    );
  };

  const userOptions = invitable.map((u) => ({
    value: u.user_id,
    label: u.display_name ? `${u.display_name} (${u.identifier})` : u.identifier,
    description: u.email || undefined,
  }));

  return (
    <div className="mx-auto flex max-w-[84rem] flex-col gap-6">
      <PageToast toast={toast} onDismiss={() => setToast(null)} />

      <header className="flex flex-col gap-4 pt-2 sm:flex-row sm:items-end">
        <div className="min-w-0 flex-1">
          <h1 className="text-balance text-2xl font-semibold tracking-[-0.02em] sm:text-[28px]">
            {t("admin_projects.title")}
          </h1>
          <p className="mt-1 max-w-[64ch] text-sm text-muted-foreground">{t("admin_projects.subtitle")}</p>
        </div>
        {canWrite && pageTab === "projects" && (
          <button type="button" className={solidBtn} onClick={() => setCreating(true)}>
            <FolderPlus className="h-4 w-4" aria-hidden />
            {t("admin_projects.new_project")}
          </button>
        )}
      </header>

      <TabBar
        value={pageTab}
        onChange={setPageTab}
        tabs={[
          { id: "projects", label: t("admin_projects.tab_projects") },
          { id: "settings", label: t("admin_projects.tab_settings") },
        ]}
      />

      {pageTab === "settings" ? (
        <LimitsPanel canWrite={canWrite} show={show} />
      ) : loading ? (
        <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground" role="status">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
          {t("admin_projects.loading")}
        </div>
      ) : projects.length === 0 ? (
        <div className="flex flex-col items-center rounded-3xl border border-dashed border-border px-6 py-20 text-center">
          <Folder className="mb-4 h-8 w-8 text-muted-foreground" strokeWidth={1.5} aria-hidden />
          <h2 className="text-lg font-semibold tracking-[-0.015em]">{t("admin_projects.empty_title")}</h2>
          <p className="mt-1.5 max-w-[46ch] text-sm text-muted-foreground">{t("admin_projects.empty_body")}</p>
        </div>
      ) : (
        <div className="overflow-x-auto rounded-3xl border border-border/70 bg-card">
          <table className="w-full text-left">
            <thead>
              <tr className="border-b border-border/60 text-xs font-medium uppercase tracking-wider text-muted-foreground">
                <th className="px-5 py-3.5" scope="col">{t("admin_projects.col_project")}</th>
                <th className="px-5 py-3.5" scope="col">{t("admin_projects.col_owner")}</th>
                <th className="px-5 py-3.5" scope="col">{t("admin_projects.col_members")}</th>
                <th className="px-5 py-3.5" scope="col">{t("admin_projects.col_documents")}</th>
                <th className="px-5 py-3.5" scope="col">{t("admin_projects.col_storage")}</th>
                <th className="px-5 py-3.5" scope="col">{t("admin_projects.col_chats")}</th>
                <th className="px-5 py-3.5" scope="col">{t("admin_projects.col_activity")}</th>
                <th className="px-5 py-3.5 text-right" scope="col">
                  <span className="sr-only">{t("admin_projects.col_actions")}</span>
                </th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border/40 text-sm">
              {projects.map((p) => (
                <tr
                  key={p.id}
                  className="cursor-pointer transition-colors hover:bg-secondary/40"
                  onClick={() => openDetail(p)}
                >
                  <td className="px-5 py-4">
                    <div className="font-medium text-foreground">{p.name || p.slug}</div>
                    <div className="mt-0.5 font-mono text-xs text-muted-foreground">{p.slug}</div>
                  </td>
                  <td className="px-5 py-4">{userLabel(p.owner)}</td>
                  <td className="px-5 py-4 tabular-nums">{p.members_count}</td>
                  <td className="px-5 py-4 tabular-nums">{p.documents_count}</td>
                  <td className="px-5 py-4 tabular-nums">{formatBytes(p.storage_bytes)}</td>
                  <td className="px-5 py-4 tabular-nums">{p.chats_count}</td>
                  <td className="px-5 py-4 text-xs text-muted-foreground tabular-nums">
                    {formatDate(p.last_activity_at || p.updated_at || p.created_at)}
                  </td>
                  <td className="px-5 py-4 text-right" onClick={(e) => e.stopPropagation()}>
                    <div className="inline-flex items-center gap-1">
                      <button
                        type="button"
                        onClick={() => openDetail(p)}
                        title={t("admin_projects.open")}
                        aria-label={t("admin_projects.open")}
                        className={ghostBtn}
                      >
                        <Eye className="h-4 w-4" aria-hidden />
                      </button>
                      {canWrite && (
                        <button
                          type="button"
                          onClick={() => setToDelete(p)}
                          title={t("admin_projects.delete_project")}
                          aria-label={t("admin_projects.delete_project")}
                          className={cn(ghostBtn, "hover:text-destructive")}
                        >
                          <Trash2 className="h-4 w-4" aria-hidden />
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Detail dialog: overview, members, project memory */}
      {detail && (
        <Dialog
          title={detail.name || detail.slug}
          closeLabel={t("admin_projects.close")}
          onClose={() => setDetail(null)}
          className="max-w-2xl"
        >
          <div className="flex flex-col gap-5">
            <p className="-mt-1 font-mono text-xs text-muted-foreground">{detail.slug}</p>
            <TabBar
              value={detailTab}
              onChange={switchDetailTab}
              tabs={[
                { id: "overview", label: t("admin_projects.tab_overview") },
                { id: "members", label: t("admin_projects.tab_members"), count: detail.members_count },
                { id: "memory", label: t("admin_projects.tab_memory") },
              ]}
            />

            <div className="max-h-[56vh] overflow-y-auto pr-1" role="tabpanel">
              {detailTab === "overview" &&
                (canWrite && editing ? (
                  <form onSubmit={handleEdit} className="flex flex-col gap-4">
                    <label className="flex flex-col gap-1.5">
                      <span className="text-sm font-medium">{t("admin_projects.name")}</span>
                      <input
                        required
                        autoFocus
                        value={editName}
                        onChange={(e) => setEditName(e.target.value)}
                        className={inputCls}
                      />
                    </label>
                    <label className="flex flex-col gap-1.5">
                      <span className="text-sm font-medium">{t("admin_projects.description")}</span>
                      <textarea
                        value={editDescription}
                        onChange={(e) => setEditDescription(e.target.value)}
                        rows={3}
                        className={cn(inputCls, "resize-none")}
                      />
                    </label>
                    <div className="flex justify-end gap-2 pt-1">
                      <button type="button" onClick={() => setEditing(false)} className={ghostBtn}>
                        {t("admin_projects.cancel")}
                      </button>
                      <button type="submit" disabled={busy || !editName.trim()} className={solidBtn}>
                        {busy ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
                        ) : (
                          <Save className="h-3.5 w-3.5" aria-hidden />
                        )}
                        {t("admin_projects.save")}
                      </button>
                    </div>
                  </form>
                ) : (
                  <div className="flex flex-col gap-5">
                    <p
                      className={cn(
                        "whitespace-pre-line text-sm leading-relaxed",
                        detail.description ? "text-foreground" : "text-muted-foreground",
                      )}
                    >
                      {detail.description || t("admin_projects.no_description")}
                    </p>
                    <dl className="grid gap-x-6 gap-y-3 rounded-2xl border border-border/70 p-4 text-sm sm:grid-cols-2">
                      {[
                        { icon: Crown, label: t("admin_projects.col_owner"), value: userLabel(detail.owner) },
                        { icon: Users, label: t("admin_projects.col_members"), value: String(detail.members_count) },
                        {
                          icon: FileText,
                          label: t("admin_projects.col_documents"),
                          value: `${detail.documents_count} · ${formatBytes(detail.storage_bytes)}`,
                        },
                        { icon: MessageSquare, label: t("admin_projects.col_chats"), value: String(detail.chats_count) },
                        { icon: FolderPlus, label: t("admin_projects.created_at"), value: formatDate(detail.created_at) },
                        {
                          icon: Brain,
                          label: t("admin_projects.col_activity"),
                          value: formatDate(detail.last_activity_at || detail.updated_at),
                        },
                      ].map(({ icon: Icon, label, value }) => (
                        <div key={label} className="flex min-w-0 flex-col gap-0.5">
                          <dt className="flex items-center gap-1.5 text-xs text-muted-foreground">
                            <Icon className="h-3.5 w-3.5" aria-hidden />
                            {label}
                          </dt>
                          <dd className="truncate" title={value}>
                            {value}
                          </dd>
                        </div>
                      ))}
                    </dl>
                    {canWrite && (
                      <div className="flex flex-wrap items-center gap-2 border-t border-border/60 pt-4">
                        <button
                          type="button"
                          onClick={() => setToDelete(detail)}
                          className={cn(ghostBtn, "hover:text-destructive")}
                        >
                          <Trash2 className="h-3.5 w-3.5" aria-hidden />
                          {t("admin_projects.delete_project")}
                        </button>
                        <button type="button" onClick={() => setEditing(true)} className={cn(outlineBtn, "ml-auto")}>
                          <Edit2 className="h-3.5 w-3.5" aria-hidden />
                          {t("admin_projects.edit")}
                        </button>
                      </div>
                    )}
                  </div>
                ))}

              {detailTab === "members" && (
                <div className="flex flex-col gap-4">
                  {canWrite && (
                    <form onSubmit={handleAddMember} className="flex flex-col gap-2">
                      <div className="flex flex-col gap-2 sm:flex-row sm:items-end">
                        <label className="flex min-w-0 flex-1 flex-col gap-1.5">
                          <span className="text-sm font-medium">{t("admin_projects.add_member")}</span>
                          <Select
                            value={pickedUser}
                            onChange={setPickedUser}
                            options={userOptions}
                            placeholder={
                              userOptions.length
                                ? t("admin_projects.pick_user")
                                : t("admin_projects.no_invitable")
                            }
                            disabled={userOptions.length === 0}
                          />
                        </label>
                        <label className="flex flex-col gap-1.5 sm:w-40">
                          <span className="text-sm font-medium">{t("admin_projects.member_role")}</span>
                          <Select
                            value={pickedRole}
                            onChange={setPickedRole}
                            options={[
                              { value: "member", label: t("admin_projects.role_member") },
                              { value: "admin", label: t("admin_projects.role_admin") },
                            ]}
                          />
                        </label>
                        <button
                          type="submit"
                          disabled={busy || !pickedUser}
                          className={cn(solidBtn, "h-[2.625rem] justify-center")}
                        >
                          <UserPlus className="h-3.5 w-3.5" aria-hidden />
                          {t("admin_projects.add")}
                        </button>
                      </div>
                      <p className="text-xs text-muted-foreground">{t("admin_projects.feature_hint")}</p>
                    </form>
                  )}
                  <ul className="divide-y divide-border/60 overflow-hidden rounded-2xl border border-border/70">
                    {(detail.members ?? []).map((m) => (
                      <li key={m.user_id} className="flex items-center gap-3 px-4 py-3">
                        <span
                          aria-hidden
                          style={{ "--h": hueOf(m.identifier) } as React.CSSProperties}
                          className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-[oklch(0.93_0.06_var(--h))] text-sm font-semibold uppercase text-[oklch(0.4_0.12_var(--h))] dark:bg-[oklch(0.32_0.07_var(--h))] dark:text-[oklch(0.88_0.08_var(--h))]"
                        >
                          {userLabel(m).charAt(0)}
                        </span>
                        <div className="min-w-0 flex-1">
                          <div className="truncate text-sm font-medium">{userLabel(m)}</div>
                          <div className="truncate text-xs text-muted-foreground">
                            {m.identifier}
                            {m.added_at ? ` · ${formatDate(m.added_at)}` : ""}
                          </div>
                        </div>
                        <span
                          className={cn(
                            "shrink-0 rounded-md px-2 py-0.5 text-xs font-medium",
                            m.role === "owner"
                              ? "bg-foreground text-background"
                              : m.role === "admin"
                                ? "bg-primary/15 text-primary"
                                : "bg-secondary text-muted-foreground",
                          )}
                        >
                          {m.role === "owner"
                            ? t("admin_projects.role_owner")
                            : m.role === "admin"
                              ? t("admin_projects.role_admin")
                              : t("admin_projects.role_member")}
                        </span>
                        {canWrite && m.role !== "owner" && (
                          <>
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() => void handleSetRole(m, m.role === "admin" ? "member" : "admin")}
                              title={t(m.role === "admin" ? "admin_projects.make_member" : "admin_projects.make_admin")}
                              aria-label={t(m.role === "admin" ? "admin_projects.make_member" : "admin_projects.make_admin")}
                              className={cn(ghostBtn, "h-8 w-8 shrink-0 justify-center px-0")}
                            >
                              {m.role === "admin" ? (
                                <ShieldOff className="h-3.5 w-3.5" aria-hidden />
                              ) : (
                                <ShieldCheck className="h-3.5 w-3.5" aria-hidden />
                              )}
                            </button>
                            <button
                              type="button"
                              onClick={() => setNewOwner(m)}
                              title={t("admin_projects.make_owner")}
                              aria-label={t("admin_projects.make_owner")}
                              className={cn(ghostBtn, "h-8 w-8 shrink-0 justify-center px-0")}
                            >
                              <Crown className="h-3.5 w-3.5" aria-hidden />
                            </button>
                            <button
                              type="button"
                              onClick={() => setMemberToRemove(m)}
                              title={t("admin_projects.remove_member")}
                              aria-label={t("admin_projects.remove_member")}
                              className={cn(ghostBtn, "h-8 w-8 shrink-0 justify-center px-0 hover:text-destructive")}
                            >
                              <UserMinus className="h-3.5 w-3.5" aria-hidden />
                            </button>
                          </>
                        )}
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {detailTab === "memory" && (
                <div className="flex flex-col gap-3">
                  <p className="text-xs text-muted-foreground">{t("admin_projects.memory_hint")}</p>
                  {notes === null ? (
                    <div className="flex items-center gap-2 py-6 text-sm text-muted-foreground" role="status">
                      <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
                      {t("admin_projects.loading")}
                    </div>
                  ) : notes.length === 0 ? (
                    <p className="rounded-2xl border border-dashed border-border px-6 py-8 text-center text-sm text-muted-foreground">
                      {t("admin_projects.memory_empty")}
                    </p>
                  ) : (
                    <ul className="divide-y divide-border/60 overflow-hidden rounded-2xl border border-border/70">
                      {notes.map((n) => (
                        <li key={n.id} className="flex items-start gap-3 px-4 py-3">
                          <div className="min-w-0 flex-1">
                            <p className="whitespace-pre-line text-sm">{n.content}</p>
                            <p className="mt-1 text-xs text-muted-foreground">
                              {[n.category, n.author_name || n.author, formatDate(n.created_at)]
                                .filter(Boolean)
                                .join(" · ")}
                            </p>
                          </div>
                          {canWrite && (
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() => void handleDeleteNote(n)}
                              title={t("admin_projects.delete_note")}
                              aria-label={t("admin_projects.delete_note")}
                              className={cn(ghostBtn, "h-8 w-8 shrink-0 justify-center px-0 hover:text-destructive")}
                            >
                              <Trash2 className="h-3.5 w-3.5" aria-hidden />
                            </button>
                          )}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
            </div>
          </div>
        </Dialog>
      )}

      {/* Create dialog */}
      {canWrite && creating && (
        <Dialog
          title={t("admin_projects.new_project")}
          closeLabel={t("admin_projects.cancel")}
          onClose={() => setCreating(false)}
          className="max-w-lg"
        >
          <form onSubmit={handleCreate} className="flex flex-col gap-4">
            <p className="text-sm text-muted-foreground">{t("admin_projects.create_hint")}</p>
            <label className="flex flex-col gap-1.5">
              <span className="text-sm font-medium">{t("admin_projects.name")}</span>
              <input
                required
                autoFocus
                value={createName}
                onChange={(e) => setCreateName(e.target.value)}
                className={inputCls}
              />
            </label>
            <label className="flex flex-col gap-1.5">
              <span className="text-sm font-medium">{t("admin_projects.description")}</span>
              <textarea
                value={createDescription}
                onChange={(e) => setCreateDescription(e.target.value)}
                rows={3}
                className={cn(inputCls, "resize-none")}
              />
            </label>
            <div className="flex justify-end gap-2 pt-1">
              <button type="button" onClick={() => setCreating(false)} className={ghostBtn}>
                {t("admin_projects.cancel")}
              </button>
              <button type="submit" disabled={busy || !createName.trim()} className={solidBtn}>
                {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : null}
                {t("admin_projects.create")}
              </button>
            </div>
          </form>
        </Dialog>
      )}

      {/* Delete a project: the name must be typed */}
      {canWrite && toDelete && (
        <DeleteDialog
          name={toDelete.name || toDelete.slug}
          busy={busy}
          ns="admin_projects.delete"
          t={(key, vars) => t(key, { ...vars, name: nameSlot })}
          onConfirm={() => void handleDelete()}
          onClose={() => setToDelete(null)}
        />
      )}

      {/* Remove a member / transfer the ownership */}
      {canWrite && (memberToRemove || newOwner) && (
        <Dialog
          title={memberToRemove ? t("admin_projects.remove_member") : t("admin_projects.make_owner")}
          closeLabel={t("admin_projects.cancel")}
          onClose={() => {
            setMemberToRemove(null);
            setNewOwner(null);
          }}
        >
          <div className="flex flex-col gap-4">
            <p className="text-sm leading-relaxed text-muted-foreground">
              {memberToRemove
                ? t("admin_projects.remove_member_body", { name: userLabel(memberToRemove) })
                : t("admin_projects.make_owner_body", { name: userLabel(newOwner) })}
            </p>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                className={ghostBtn}
                onClick={() => {
                  setMemberToRemove(null);
                  setNewOwner(null);
                }}
              >
                {t("admin_projects.cancel")}
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void (memberToRemove ? handleRemoveMember() : handleTransfer())}
                className={memberToRemove ? dangerBtn : solidBtn}
              >
                {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : null}
                {memberToRemove ? t("admin_projects.remove") : t("admin_projects.confirm")}
              </button>
            </div>
          </div>
        </Dialog>
      )}
    </div>
  );
}

/** Underlined tab strip shared by the page and the detail dialog. */
function TabBar<V extends string>({
  value,
  onChange,
  tabs,
}: {
  value: V;
  onChange: (v: V) => void;
  tabs: { id: V; label: string; count?: number }[];
}) {
  return (
    <div role="tablist" className="flex gap-1 border-b border-border">
      {tabs.map((tab) => {
        const active = tab.id === value;
        return (
          <button
            key={tab.id}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(tab.id)}
            className={cn(
              "focus-ring -mb-px flex items-center gap-2 border-b-2 px-3 pb-2.5 pt-1 text-sm font-medium transition-colors",
              active ? "border-foreground text-foreground" : "border-transparent text-muted-foreground hover:text-foreground",
            )}
          >
            {tab.label}
            {tab.count !== undefined && (
              <span className="rounded-md bg-secondary px-1.5 py-0.5 text-[11px] font-medium tabular-nums text-muted-foreground">
                {tab.count}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}

/**
 * Tab "Impostazioni": per-tenant project limits (`/admin/project-settings`).
 * Only changed fields are sent; the backend validates them (`invalid_limit`).
 */
function LimitsPanel({
  canWrite,
  show,
}: {
  canWrite: boolean;
  show: (message: string, variant?: "success" | "error") => void;
}) {
  const t = useT();
  const [limits, setLimits] = useState<ProjectLimits | null>(null);
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    const res = await apiFetch(`${apiBase()}/admin/project-settings`);
    if (!res.ok) {
      show(await errorOf(res), "error");
      return;
    }
    const data: ProjectLimits = await res.json();
    setLimits(data);
    setDraft({
      ...Object.fromEntries(LIMIT_FIELDS.map((f) => [f, String(data[f])])),
      allowed_types: data.allowed_types.join(", "),
    });
  }, [show]);

  useEffect(() => {
    // Fetch-on-mount (repo convention for data pages).
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load]);

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!limits) return;
    const patch: Record<string, unknown> = {};
    for (const f of LIMIT_FIELDS) {
      const n = Number(draft[f]);
      if (!Number.isInteger(n) || n < 1) {
        show(t("admin_projects.limits_invalid", { field: t(`admin_projects.limit.${f}`) }), "error");
        return;
      }
      if (n !== limits[f]) patch[f] = n;
    }
    const types = (draft.allowed_types || "")
      .split(/[\s,]+/)
      .map((x) => x.trim().toLowerCase().replace(/^\./, ""))
      .filter(Boolean);
    if (types.join(",") !== limits.allowed_types.join(",")) patch.allowed_types = types;
    if (Object.keys(patch).length === 0) return;
    setSaving(true);
    try {
      const res = await apiFetch(`${apiBase()}/admin/project-settings`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      if (!res.ok) {
        show(await errorOf(res), "error");
        return;
      }
      show(t("admin_projects.limits_saved"));
      await load();
    } finally {
      setSaving(false);
    }
  };

  if (!limits) {
    return (
      <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground" role="status">
        <Loader2 className="h-4 w-4 animate-spin" aria-hidden />
        {t("admin_projects.loading")}
      </div>
    );
  }

  return (
    <form onSubmit={save} className="flex max-w-3xl flex-col gap-5 rounded-3xl border border-border/70 bg-card p-6">
      <p className="text-sm text-muted-foreground">{t("admin_projects.limits_hint")}</p>
      <div className="grid gap-4 sm:grid-cols-2">
        {LIMIT_FIELDS.map((f) => (
          <label key={f} className="flex flex-col gap-1.5">
            <span className="text-sm font-medium">{t(`admin_projects.limit.${f}`)}</span>
            <input
              type="number"
              min={1}
              step={1}
              disabled={!canWrite}
              value={draft[f] ?? ""}
              onChange={(e) => setDraft((d) => ({ ...d, [f]: e.target.value }))}
              className={inputCls}
            />
          </label>
        ))}
      </div>
      <label className="flex flex-col gap-1.5">
        <span className="text-sm font-medium">{t("admin_projects.limit.allowed_types")}</span>
        <input
          disabled={!canWrite}
          value={draft.allowed_types ?? ""}
          onChange={(e) => setDraft((d) => ({ ...d, allowed_types: e.target.value }))}
          className={inputCls}
        />
        <span className="text-xs text-muted-foreground">{t("admin_projects.limit.allowed_types_hint")}</span>
      </label>
      {canWrite && (
        <div className="flex justify-end">
          <button type="submit" disabled={saving} className={solidBtn}>
            {saving ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden /> : <Save className="h-3.5 w-3.5" aria-hidden />}
            {t("admin_projects.save")}
          </button>
        </div>
      )}
    </form>
  );
}
