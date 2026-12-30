"use client";

/**
 * "I miei agenti" page (route `/profiles`): a grid of colour posters, one per personal agent of the user
 * (`/v1/me/profiles`), with "new chat", edit and a menu (duplicate, delete).
 *
 * Role: lists the agents and runs their actions; creating and editing both happen in `AgentEditorDialog`. With no agent
 * the page shows ready examples one click away. Look of the AION Desktop Agents page, shared with Progetti and
 * Automazioni (`components/poster/*`).
 * Rules of the backend: creating, editing and duplicating need the `private_profiles` chat feature (`can_create`);
 * without it those actions are hidden and a note says why, while existing agents stay usable and deletable. Creating
 * also stops at the per-user limit.
 */
import { AlertTriangle, Copy, Ellipsis, Loader2, Plus, Puzzle, Trash2 } from "lucide-react";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState, type CSSProperties } from "react";

import type { ProfileItem } from "@/components/chat/ProfileSelectorDropdown";
import { DeleteDialog } from "@/components/poster/DeleteDialog";
import { tileSpan } from "@/components/poster/grid-fill";
import { colorStyle, lookOf, SymbolIcon } from "@/components/poster/look";
import { anchorOf, type MenuAnchor } from "@/components/poster/menu-anchor";
import { PosterMenu } from "@/components/poster/PosterMenu";
import { PosterPage } from "@/components/poster/PosterPage";
import { useToast } from "@/components/poster/useToast";
import { fetchProfiles } from "@/lib/api/aion";
import {
  deleteMyProfile,
  duplicateProfile,
  fetchBuildingBlocks,
  listMyProfiles,
  looseTools,
  pluginsOf,
  PROFILE_PARTS,
  type BuildingBlocks,
  type MyProfile,
  type MyProfilesList,
  type PluginBlock,
} from "@/lib/api/my-profiles";
import { useStoredToken, useStoredUserId } from "@/lib/auth/use-stored-auth";
import { setPendingAgent } from "@/lib/chat/pending-agent";
import { useT } from "@/lib/i18n/use-t";
import { randomUUID } from "@/lib/uuid";
import { AgentEditorDialog } from "./AgentEditorDialog";
import { EXAMPLES, type AgentExample } from "./agent-examples";
import { describeSaveError } from "./errors";

const EMPTY_BLOCKS: BuildingBlocks = { skills: [], mcp_servers: [], native_tool_groups: [], plugins: [] };

/**
 * One agent. A click anywhere that is not another button edits it: the hit area of "Edit" covers the poster (`.hit` in
 * agents.css), because the poster cannot be a button while it contains buttons.
 */
function AgentPoster({
  agent,
  plugins,
  index,
  busy,
  onChat,
  onEdit,
  onMenu,
}: {
  agent: MyProfile;
  /** Plugins the user may use, to count the ones of the agent. */
  plugins: PluginBlock[];
  /** Place in the grid: staggered entrance, and the first poster is double width. */
  index: number;
  busy: boolean;
  onChat: () => void;
  /** Omitted when the user may not edit personal agents. */
  onEdit?: () => void;
  onMenu: (trigger: HTMLElement) => void;
}) {
  const t = useT();
  const look = lookOf(agent);
  const revoked = PROFILE_PARTS.reduce((n, part) => n + agent.unavailable[part].length, 0);
  return (
    <li className={`ag-ps${index === 0 ? " w" : ""}`} style={{ ...colorStyle(look.color), "--i": index } as CSSProperties}>
      <SymbolIcon symbol={look.symbol} className="big" />
      {/* An administrator took something away: the agent works without it until the user saves again. */}
      {revoked > 0 ? (
        <span className="po-st" title={t("myProfilesPage.card_revoked", { count: revoked })}>
          <AlertTriangle aria-hidden />
          {t("agents_ui.revoked", { count: revoked })}
        </span>
      ) : null}
      <h2>{agent.name}</h2>
      {agent.description ? <p>{agent.description}</p> : null}
      <div className="po-meta">
        <span>
          <Puzzle aria-hidden />
          <span>
            {t("myProfilesPage.count_plugins", {
              count: pluginsOf(agent, plugins).length + looseTools(agent.native_tool_groups, plugins).length,
            })}
          </span>
        </span>
      </div>
      <div className="ac">
        <button type="button" className="ag-btn go" onClick={onChat}>
          {t("cards.new_chat")}
        </button>
        {onEdit ? (
          <button type="button" className="ag-btn hit" onClick={onEdit}>
            {t("myProfilesPage.edit")}
          </button>
        ) : null}
        <button
          type="button"
          className="ag-btn sq"
          aria-haspopup="menu"
          aria-label={t("cards.moreFor", { name: agent.name })}
          title={t("cards.more")}
          disabled={busy}
          onClick={(e) => onMenu(e.currentTarget)}
        >
          <Ellipsis aria-hidden />
        </button>
      </div>
    </li>
  );
}

/** First run: the invitation to create an agent beside four examples, which open the editor already filled. */
function FirstRun({ onCreate }: { onCreate: (example?: AgentExample) => void }) {
  const t = useT();
  return (
    <div className="po-first">
      <button type="button" className="ag-nw" onClick={() => onCreate()}>
        <Plus aria-hidden />
        <b>{t("agents_ui.first_title")}</b>
        <p>{t("agents_ui.first_text")}</p>
      </button>
      <ul className="po-exs">
        {EXAMPLES.slice(0, 4).map((ex, i) => (
          <li key={ex.id} style={{ "--i": i + 1 } as CSSProperties}>
            <button type="button" className="ag-ps po-ex" style={colorStyle(ex.color)} onClick={() => onCreate(ex)}>
              <SymbolIcon symbol={ex.symbol} className="big" />
              <b className="t">{t(`agents_ui.examples.${ex.id}.title`)}</b>
              <span className="d">{t(`agents_ui.examples.${ex.id}.short`)}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function MyProfilesPanel() {
  const t = useT();
  const router = useRouter();
  const userId = useStoredUserId();
  const token = useStoredToken();
  const { text: toast, say } = useToast();

  /** Null until the first load finished. */
  const [data, setData] = useState<MyProfilesList | null>(null);
  const [blocks, setBlocks] = useState<BuildingBlocks>(EMPTY_BLOCKS);
  /** Agents the user may copy: allowed global ones and their own. */
  const [sources, setSources] = useState<ProfileItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  /** Open editor: an agent to edit, or `null` with an optional example to create one. */
  const [editing, setEditing] = useState<{ agent: MyProfile | null; example?: AgentExample } | null>(null);
  const [menu, setMenu] = useState<(MenuAnchor & { agent: MyProfile }) | null>(null);
  const [deleting, setDeleting] = useState<MyProfile | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    if (!userId) return;
    try {
      const [list, b, all] = await Promise.all([listMyProfiles(userId, token), fetchBuildingBlocks(userId, token), fetchProfiles(userId, token)]);
      setData(list);
      setBlocks(b);
      setSources(all.filter((p) => p.slug).map((p) => ({ name: p.name, slug: p.slug as string, description: p.description, private: p.private })));
      setError(null);
    } catch (err) {
      setError(describeSaveError(err, t));
    }
  }, [userId, token, t]);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- fetch on mount / auth change
    void load();
  }, [load]);

  const agents = data?.items ?? [];
  const canEdit = !!data?.can_create;
  const atLimit = !!data && agents.length >= data.limits.max_profiles;
  const canCreate = canEdit && !atLimit;
  const create = (example?: AgentExample) => setEditing({ agent: null, example });

  /** New chat with `agent`: the chat page picks the choice up, the conversation is created by the first message. */
  const startChat = (agent: MyProfile) => {
    const id = randomUUID();
    setPendingAgent(id, agent.slug);
    router.push(`/c/${id}`);
  };

  const duplicate = async (agent: MyProfile) => {
    setBusy(true);
    try {
      await duplicateProfile(userId, agent.slug, t("myProfilesPage.copy_name", { name: agent.name }), token);
      await load();
      say(t("agents_ui.duplicated"));
    } catch (err) {
      setError(describeSaveError(err, t));
    } finally {
      setBusy(false);
    }
  };

  const confirmDelete = async () => {
    if (!deleting) return;
    setBusy(true);
    setDeleteError(null);
    try {
      const res = await deleteMyProfile(userId, deleting.slug, token);
      setDeleting(null);
      // Automations that used the agent were paused by the backend: say it here or nobody would know.
      say(res.paused_jobs ? t("myProfilesPage.deleted_paused", { count: res.paused_jobs }) : t("myProfilesPage.deleted"));
      await load();
    } catch (err) {
      setDeleteError(describeSaveError(err, t));
    } finally {
      setBusy(false);
    }
  };

  return (
    <PosterPage
      title={t("myProfilesPage.title")}
      subtitle={t("agents_ui.subtitle")}
      error={error}
      toast={toast}
      action={
        canCreate && agents.length > 0 ? (
          <button type="button" className="ag-btn pri" onClick={() => create()}>
            <Plus aria-hidden />
            {t("myProfilesPage.new")}
          </button>
        ) : null
      }
    >
      {!data && !error ? (
        <p className="ag-none">
          <Loader2 className="mx-auto mb-2 animate-spin" size={16} aria-hidden />
          {t("myProfilesPage.loading")}
        </p>
      ) : null}
      {data && !canEdit ? <p className="po-info">{t("myProfilesPage.create_disabled")}</p> : null}
      {data && canEdit && atLimit ? <p className="po-info">{t("myProfilesPage.limit_reached", { max: data.limits.max_profiles })}</p> : null}

      {data && agents.length === 0 ? canCreate ? <FirstRun onCreate={create} /> : <p className="ag-none">{t("myProfilesPage.empty")}</p> : null}
      {agents.length > 0 ? (
        <ul className="ag-gr po-gr">
          {agents.map((agent, i) => (
            <AgentPoster
              key={agent.slug}
              agent={agent}
              plugins={blocks.plugins}
              index={i}
              busy={busy}
              onChat={() => startChat(agent)}
              onEdit={canEdit ? () => setEditing({ agent }) : undefined}
              // Pressing the button of the menu that is already open closes it.
              onMenu={(trigger) => setMenu(menu?.trigger === trigger ? null : { agent, ...anchorOf(trigger) })}
            />
          ))}
          {canCreate ? (
            <li className="po-new" style={tileSpan(agents.length)}>
              <button type="button" className="ag-nw" onClick={() => create()}>
                <Plus aria-hidden />
                <b>{t("myProfilesPage.new")}</b>
                <p>{t("agents_ui.new_tile")}</p>
              </button>
            </li>
          ) : null}
        </ul>
      ) : null}

      {menu ? (
        <PosterMenu
          anchor={menu}
          onClose={() => setMenu(null)}
          items={[
            ...(canCreate ? [{ icon: Copy, label: t("myProfilesPage.duplicate"), onSelect: () => void duplicate(menu.agent) }] : []),
            {
              icon: Trash2,
              label: t("myProfilesPage.delete"),
              danger: true,
              onSelect: () => {
                setDeleteError(null);
                setDeleting(menu.agent);
              },
            },
          ]}
        />
      ) : null}
      {editing && data && canEdit ? (
        <AgentEditorDialog
          profile={editing.agent}
          startWith={editing.example}
          blocks={blocks}
          sources={sources}
          maxInstructions={data.limits.max_instructions}
          userId={userId}
          token={token}
          onClose={() => setEditing(null)}
          onSaved={(saved, created) => {
            // A saved edit is confirmed inside the dialog, which stays open.
            if (created) {
              setEditing(null);
              say(t("agents_ui.created", { name: saved.name }));
            }
            void load();
          }}
        />
      ) : null}
      {deleting ? (
        <DeleteDialog
          name={deleting.name}
          text={t("agents_ui.delete_text")}
          confirmLabel={t("myProfilesPage.delete_confirm")}
          typeName
          busy={busy}
          error={deleteError}
          onConfirm={() => void confirmDelete()}
          onClose={() => setDeleting(null)}
        />
      ) : null}
    </PosterPage>
  );
}
