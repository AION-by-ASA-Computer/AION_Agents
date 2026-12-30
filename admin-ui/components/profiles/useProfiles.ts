"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { apiFetch } from "@/lib/api/headers";
import { apiBase } from "@/lib/api";
import type { ToastState } from "@/components/PageToast";
import { matchConnectorRow } from "@/lib/mcpConnectorUi";
import { type IntegrationPolicyRow } from "@/lib/mcpIntegrationPolicy";
import { oauthAdminSetupPending } from "@/lib/mcpOAuthSetup";
import { useT } from "@/lib/i18n/use-t";
import { pluginsApi, type PluginItem } from "@/components/plugins/api";
import { partsToRemove, starterPlugins, usage } from "@/components/plugins/logic";

export type Profile = {
  name: string;
  slug?: string;
  description?: string;
  instructions?: string;
  skills: string[];
  critical_skills: string[];
  mcp_servers: string[];
  native_tool_groups: string[];
  /**
   * Sub-agent allowlist: slugs of the other profiles this agent may delegate
   * to with the `delegate_to_agent` tool (see docs/agents/subagents.md).
   * Empty = the agent cannot delegate. The backend rejects unknown slugs and
   * drops the profile's own slug on save.
   */
  subagents: string[];
  /**
   * "Modelli LLM": slug of the LLM provider the profile's chats start with and
   * its reasoning level (`off|min|medium|max`). `null` = system default
   * (default provider, thinking on at `medium`). chat-ui applies them when the
   * profile is selected; the backend uses them as fallback for other channels.
   */
  llm_provider: string | null;
  reasoning_level: ReasoningLevel | null;
  /**
   * Library datasets linked to the agent. Not part of the profile YAML:
   * loaded from GET /admin/profiles/{slug}/datasets and saved separately
   * with PUT after the profile itself (new agent: after creation).
   */
  dataset_ids: string[];
  /** "Cita fonti originali": ask the agent to cite original files/pages. */
  cite_original_sources: boolean;
};

/** Reasoning levels a profile may set (same scale as the channel configs). */
export type ReasoningLevel = "off" | "min" | "medium" | "max";
export const REASONING_LEVELS: ReasoningLevel[] = ["off", "min", "medium", "max"];

/** Enabled LLM provider as listed by `GET /v1/llm-providers` (model picker). */
export type LlmProviderOption = {
  slug: string;
  display_name: string;
  model_name: string;
  is_default: boolean;
};

/**
 * Row of `GET /admin/profiles`. `manageable` (Phase 6) tells whether the caller
 * may edit the profile; the list also carries the others because other pages
 * use it as a picker, so the Profiles page keeps only the manageable ones.
 */
export type ProfileSummary = Profile & { manageable?: boolean };

export type SkillInfo = { description: string; tags: string[] };

const LAST_KEY = "aion_last_selected_profile";

/** Canonical profile key for API paths (backend resolves slug only). */
export function profileSlug(p: { slug?: string; name?: string }): string {
  if (p.slug) return p.slug;
  return (p.name || "").trim().toLowerCase().replace(/\s+/g, "_");
}

function normalize(data: Partial<Profile> & { name?: string }): Profile {
  return {
    ...data,
    name: data.name || "",
    skills: Array.isArray(data.skills) ? data.skills : [],
    critical_skills: Array.isArray(data.critical_skills) ? data.critical_skills : [],
    mcp_servers: Array.isArray(data.mcp_servers) ? data.mcp_servers : [],
    native_tool_groups: Array.isArray(data.native_tool_groups) ? data.native_tool_groups : [],
    subagents: Array.isArray(data.subagents) ? data.subagents : [],
    // Always present (null = system default) so the save payload sends them
    // explicitly and the dirty check compares like with like.
    llm_provider: data.llm_provider || null,
    reasoning_level: REASONING_LEVELS.includes(data.reasoning_level as ReasoningLevel)
      ? (data.reasoning_level as ReasoningLevel)
      : null,
    dataset_ids: Array.isArray(data.dataset_ids) ? data.dataset_ids : [],
    cite_original_sources: data.cite_original_sources !== false,
  };
}

function snapshot(p: Profile | null): string | null {
  return p ? JSON.stringify(normalize(p)) : null;
}

/** True for names with a wildcard, allowed in the YAML of an agent (`sql_*`). */
const isPattern = (name: string) => name.includes("*");

/** Whether the caller may add this item to an agent. */
type CanAdd = (type: "skill" | "mcp_server" | "native_tool_group", id: string) => boolean;

/** Parts of AION's basic plugins, which every new agent starts with, limited to what the caller may add. */
function starterParts(plugins: PluginItem[], canAdd: CanAdd) {
  const starters = starterPlugins(plugins);
  const skills = starters.flatMap((x) => x.skills).filter((id) => canAdd("skill", id));
  return {
    skills,
    critical_skills: skills.filter((s) => s === "core_protocol"),
    mcp_servers: starters.flatMap((x) => x.mcp_servers).filter((id) => canAdd("mcp_server", id)),
    native_tool_groups: starters.flatMap((x) => x.native_tool_groups).filter((id) => canAdd("native_tool_group", id)),
  };
}

/**
 * Parts in a wizard answer. The backend proposes whole plugins; what the caller may not add is left out, or the save
 * would be refused, while what the agent already has (`current`) stays.
 */
function wizardParts(data: Record<string, unknown>, canAdd: CanAdd, current?: Profile) {
  const pick = (key: "skills" | "mcp_servers" | "native_tool_groups", type: Parameters<CanAdd>[0]) => {
    const held = current?.[key] ?? [];
    const list = data[key];
    if (!Array.isArray(list)) return held;
    return (list as string[]).filter((id) => held.includes(id) || canAdd(type, id));
  };
  return {
    skills: pick("skills", "skill"),
    mcp_servers: pick("mcp_servers", "mcp_server"),
    native_tool_groups: pick("native_tool_groups", "native_tool_group"),
  };
}

type T = (key: string, vars?: Record<string, string | number>) => string;

/**
 * Readable error of a failed profile request. Besides plain string details it
 * explains the Phase 6 scoping refusals (`src/access/manage.py`):
 * `resource_not_allowed` (skills / MCP servers / native tools the caller may
 * not use, listed) and `resource_not_manageable` (a profile outside the
 * caller's scope). `t` is optional for callers that only need the raw detail.
 */
async function errorDetail(res: Response, t?: T): Promise<string> {
  const err = await res.json().catch(() => ({}));
  const d = err?.detail;
  if (typeof d === "string") return d;
  if (t && d && typeof d === "object") {
    if (d.code === "resource_not_allowed") {
      const items = d.items && typeof d.items === "object" ? (Object.values(d.items) as unknown[]).flat().map(String) : [];
      return t("admin_profiles.toast.resource_not_allowed", { items: items.join(", ") });
    }
    if (d.code === "resource_not_manageable") return t("admin_profiles.toast.resource_not_manageable");
    if (typeof d.message === "string") return d.message;
  }
  return `HTTP ${res.status}`;
}

function download(blob: Blob, filename: string) {
  const url = window.URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.URL.revokeObjectURL(url);
}

export function useProfiles() {
  const t = useT();
  const k = "admin_profiles.toast";
  const [profiles, setProfiles] = useState<ProfileSummary[]>([]);
  const [listLoaded, setListLoaded] = useState(false);
  const [selected, setSelected] = useState<Profile | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const [loadingProfile, setLoadingProfile] = useState(false);
  const [saving, setSaving] = useState(false);
  const [toast, setToast] = useState<ToastState>(null);

  const [skills, setSkills] = useState<Record<string, SkillInfo>>({});
  const [mcpDescriptions, setMcpDescriptions] = useState<Record<string, string>>({});
  const [registryBySlug, setRegistryBySlug] = useState<
    Record<string, { type?: string; aion_connector_id?: string; description?: string }>
  >({});
  const [integrationBySlug, setIntegrationBySlug] = useState<Record<string, IntegrationPolicyRow>>({});
  const [connectorRows, setConnectorRows] = useState<Record<string, unknown>[]>([]);
  // Plugins the caller may see: what the editor turns on and off.
  const [plugins, setPlugins] = useState<PluginItem[]>([]);
  // Until the list is there the editor cannot tell which plugin an item belongs to.
  const [pluginsState, setPluginsState] = useState<"loading" | "ready" | "error">("loading");
  // Enabled LLM providers for the "Modelli LLM" tab.
  const [llmProviders, setLlmProviders] = useState<LlmProviderOption[]>([]);

  const [wizardLoading, setWizardLoading] = useState(false);
  const [refineLoading, setRefineLoading] = useState(false);
  /** Name of an imported draft the admin was told will replace the agent of the same name. */
  const mayReplace = useRef<string | null>(null);

  const open = useCallback((p: Profile | null, persisted: boolean) => {
    const n = p ? normalize(p) : null;
    setSelected(n);
    setSaved(persisted ? snapshot(n) : null);
  }, []);

  const loadDetail = useCallback(
    async (slug: string): Promise<Profile> => {
      const [res, datasetsRes] = await Promise.all([
        apiFetch(`${apiBase()}/admin/profiles/${encodeURIComponent(slug)}`),
        // Links live outside the profile YAML: GET returns { dataset_ids, datasets }.
        apiFetch(`${apiBase()}/admin/profiles/${encodeURIComponent(slug)}/datasets`),
      ]);
      if (!res.ok) throw new Error(await errorDetail(res));
      const data = await res.json();
      if (!datasetsRes.ok) {
        // Never treat a failed links request as "no datasets": saving the
        // profile would silently detach every linked dataset.
        throw new Error(await errorDetail(datasetsRes));
      }
      const link = (await datasetsRes.json()) as { dataset_ids?: unknown };
      const datasetIds = Array.isArray(link.dataset_ids)
        ? link.dataset_ids.map(String)
        : [];
      return normalize({ ...data, dataset_ids: datasetIds });
    },
    [],
  );

  const fetchProfiles = useCallback(
    async (selectFirst: boolean) => {
      try {
        const res = await apiFetch(`${apiBase()}/admin/profiles`);
        if (!res.ok) throw new Error(await errorDetail(res));
        // Phase 6: only the profiles the caller may manage (super-admins get all of them flagged true).
        const data: ProfileSummary[] = ((await res.json()) as ProfileSummary[])
          .filter((p) => p.manageable !== false)
          .map((p) => ({ ...normalize(p), manageable: p.manageable }));
        setProfiles(data);
        if (selectFirst && data.length > 0) {
          let last: string | null = null;
          try {
            last = localStorage.getItem(LAST_KEY);
          } catch {
            // storage unavailable
          }
          const target = last && data.some((p) => profileSlug(p) === last) ? last : profileSlug(data[0]);
          open(await loadDetail(target), true);
        }
      } catch (e) {
        setToast({ message: t(`${k}.backend_error`, { error: (e as Error).message }), variant: "error" });
      } finally {
        setListLoaded(true);
      }
    },
    [loadDetail, open, t],
  );

  /** Loads the plugin list; also the "try again" of the Plugins tab. */
  const loadPlugins = useCallback(async () => {
    try {
      setPlugins((await pluginsApi.list()).items);
      setPluginsState("ready");
    } catch (e) {
      console.error("Failed to load plugins", e);
      setPluginsState("error");
    }
  }, []);

  const fetchMetadata = useCallback(async () => {
    // On its own: a failure here must not stop the rest of the editor.
    void loadPlugins();
    try {
      const [skillsRes, mcpRes, nativeRes, integrationsRes, catalogRes, providersRes] = await Promise.all([
        apiFetch(`${apiBase()}/admin/skills?status=verified`),
        apiFetch(`${apiBase()}/admin/registry`),
        apiFetch(`${apiBase()}/admin/native-tools`),
        apiFetch(`${apiBase()}/admin/mcp-integrations`),
        apiFetch(`${apiBase()}/admin/mcp/connector-catalog`),
        // Chat-side list (enabled providers only): readable by anyone who can
        // edit profiles, unlike /admin/llm-providers (settings area).
        apiFetch(`${apiBase()}/v1/llm-providers`),
      ]);
      const skillsMap: Record<string, SkillInfo> = skillsRes.ok ? await skillsRes.json() : {};
      const registry: Record<string, { description?: string; type?: string; aion_connector_id?: string }> =
        mcpRes.ok ? await mcpRes.json() : {};
      const native = nativeRes.ok ? await nativeRes.json() : null;
      const descriptions: Record<string, string> = {};
      for (const [key, cfg] of Object.entries(registry)) descriptions[key] = cfg?.description || "";
      if (native?.bundles) {
        for (const [key, bundle] of Object.entries(native.bundles)) {
          descriptions[key] = (bundle as { description?: string })?.description || "";
        }
      }
      if (integrationsRes.ok) {
        const data = await integrationsRes.json();
        const map: Record<string, IntegrationPolicyRow> = {};
        for (const row of (data.integrations || []) as IntegrationPolicyRow[]) map[row.server_slug] = row;
        setIntegrationBySlug(map);
      }
      if (catalogRes.ok) {
        const data = await catalogRes.json();
        setConnectorRows(Array.isArray(data.connectors) ? data.connectors : []);
      }
      if (providersRes.ok) {
        const data = await providersRes.json();
        setLlmProviders(Array.isArray(data) ? data : []);
      }
      setSkills(skillsMap);
      setMcpDescriptions(descriptions);
      setRegistryBySlug(registry);
    } catch (e) {
      console.error("Failed to fetch available metadata", e);
    }
  }, [loadPlugins]);

  useEffect(() => {
    const id = setTimeout(() => {
      void fetchProfiles(true);
      void fetchMetadata();
    }, 0);
    return () => clearTimeout(id);
  }, [fetchProfiles, fetchMetadata]);

  const mcpAwaitingSetup = useCallback(
    (slug: string) => {
      const cfg = registryBySlug[slug];
      const policy = integrationBySlug[slug];
      const connector = matchConnectorRow(slug, cfg?.aion_connector_id || policy?.aion_connector_id || undefined, connectorRows);
      return oauthAdminSetupPending(policy?.oauth_config, connector, cfg);
    },
    [registryBySlug, integrationBySlug, connectorRows],
  );

  const select = useCallback(
    async (slug: string) => {
      setLoadingProfile(true);
      try {
        open(await loadDetail(slug), true);
        try {
          localStorage.setItem(LAST_KEY, slug);
        } catch {
          // storage unavailable
        }
      } catch (e) {
        setToast({ message: t(`${k}.load_error`, { error: (e as Error).message }), variant: "error" });
      } finally {
        setLoadingProfile(false);
      }
    },
    [loadDetail, open, t],
  );

  const update = useCallback((patch: Partial<Profile> | ((p: Profile) => Partial<Profile>)) => {
    setSelected((prev) => (prev ? { ...prev, ...(typeof patch === "function" ? patch(prev) : patch) } : prev));
  }, []);

  /** New draft with AION's basic plugins, limited to the parts the caller may add. */
  const createBlank = useCallback((canAdd: CanAdd) => {
    open(
      {
        name: "",
        description: t("admin_profiles.new_description"),
        instructions: t("admin_profiles.new_instructions"),
        ...starterParts(plugins, canAdd),
        subagents: [],
        llm_provider: null,
        reasoning_level: null,
        dataset_ids: [],
        cite_original_sources: true,
      },
      false,
    );
  }, [open, plugins, t]);

  const isPersisted = useMemo(
    () => !!selected && profiles.some((p) => profileSlug(p) === profileSlug(selected)) && saved !== null,
    [profiles, selected, saved],
  );
  const dirty = useMemo(() => !!selected && snapshot(selected) !== saved, [selected, saved]);

  const save = useCallback(async () => {
    if (!selected) return;
    if (!selected.name.trim()) {
      setToast({ message: t(`${k}.name_required`), variant: "error" });
      return;
    }
    // Saving writes by slug: a new draft must not silently replace the agent that already has this name.
    if (saved === null && mayReplace.current !== selected.name && profiles.some((p) => profileSlug(p) === profileSlug(selected))) {
      setToast({ message: t(`${k}.name_taken`, { name: selected.name }), variant: "error" });
      return;
    }
    setSaving(true);
    try {
      const blocked = selected.mcp_servers.filter((s) => mcpAwaitingSetup(s));
      // dataset_ids is not a profile YAML field: saved by the PUT below.
      const { dataset_ids, ...profileFields } = selected;
      const payload = {
        ...profileFields,
        mcp_servers: profileFields.mcp_servers.filter((s) => !mcpAwaitingSetup(s)),
      };
      const res = await apiFetch(`${apiBase()}/admin/profiles`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) throw new Error(await errorDetail(res, t));
      const data = await res.json();
      const slug = data.slug || profileSlug(selected);
      // Replace the agent's datasets in one call (attaching requires managing both).
      const linksRes = await apiFetch(`${apiBase()}/admin/profiles/${encodeURIComponent(slug)}/datasets`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ dataset_ids }),
      });
      if (!linksRes.ok) throw new Error(await errorDetail(linksRes, t));
      try {
        localStorage.setItem(LAST_KEY, slug);
      } catch {
        // storage unavailable
      }
      setToast(
        blocked.length > 0
          ? { message: t(`${k}.saved_without_mcp`, { servers: blocked.join(", ") }), variant: "warning" }
          : { message: t(`${k}.saved`), variant: "success" },
      );
      await fetchProfiles(false);
      open(await loadDetail(slug), true);
    } catch (e) {
      setToast({ message: t(`${k}.save_error`, { error: (e as Error).message }), variant: "error" });
    } finally {
      setSaving(false);
    }
  }, [selected, saved, profiles, mcpAwaitingSetup, fetchProfiles, loadDetail, open, t]);

  const remove = useCallback(async () => {
    if (!selected) return false;
    setSaving(true);
    try {
      const res = await apiFetch(`${apiBase()}/admin/profiles/${encodeURIComponent(profileSlug(selected))}`, {
        method: "DELETE",
      });
      if (!res.ok) throw new Error(await errorDetail(res, t));
      try {
        localStorage.removeItem(LAST_KEY);
      } catch {
        // storage unavailable
      }
      open(null, false);
      await fetchProfiles(false);
      setToast({ message: t(`${k}.deleted`), variant: "success" });
      return true;
    } catch (e) {
      setToast({ message: t(`${k}.delete_error`, { error: (e as Error).message }), variant: "error" });
      return false;
    } finally {
      setSaving(false);
    }
  }, [selected, fetchProfiles, open, t]);

  /** Drops an unsaved draft without touching the server. */
  const discardDraft = useCallback(() => open(null, false), [open]);

  /**
   * Skills of an agent as single names. Patterns cannot be edited one by one,
   * so the first change replaces them with the skills they stand for.
   */
  const skillNames = useCallback(
    (p: Profile): string[] => {
      if (!p.skills.some(isPattern)) return p.skills;
      const known = Object.keys(skills).filter((name) => usage(p, { skills: [name], mcp_servers: [], native_tool_groups: [] }) === "on");
      return [...new Set([...p.skills.filter((s) => !isPattern(s)), ...known])];
    },
    [skills],
  );

  const toggleSkill = useCallback(
    (skill: string) =>
      update((p) => {
        const names = skillNames(p);
        const on = names.includes(skill);
        return {
          skills: on ? names.filter((s) => s !== skill) : [...names, skill],
          critical_skills: on ? p.critical_skills.filter((s) => s !== skill) : p.critical_skills,
        };
      }),
    [update, skillNames],
  );

  const toggleCritical = useCallback(
    (skill: string) =>
      update((p) => ({
        critical_skills: p.critical_skills.includes(skill)
          ? p.critical_skills.filter((s) => s !== skill)
          : [...p.critical_skills, skill],
      })),
    [update],
  );

  const toggleMcp = useCallback(
    (mcp: string) => {
      if (!selected) return;
      if (mcpAwaitingSetup(mcp) && !selected.mcp_servers.includes(mcp)) {
        setToast({ message: t(`${k}.mcp_needs_oauth`), variant: "warning" });
        return;
      }
      update((p) => ({
        mcp_servers: p.mcp_servers.includes(mcp) ? p.mcp_servers.filter((s) => s !== mcp) : [...p.mcp_servers, mcp],
      }));
    },
    [selected, mcpAwaitingSetup, update, t],
  );

  /**
   * Adds every part of a plugin to the draft, or removes them all when they are
   * all there (except what another plugin of the agent needs). A plugin present
   * only in part becomes complete.
   */
  const togglePlugin = useCallback(
    (plugin: PluginItem) => {
      if (!selected) return;
      const names = skillNames(selected);
      const off = usage({ ...selected, skills: names }, plugin) === "on";
      if (!off && plugin.mcp_servers.some((s) => mcpAwaitingSetup(s) && !selected.mcp_servers.includes(s))) {
        setToast({ message: t(`${k}.mcp_needs_oauth`), variant: "warning" });
        return;
      }
      const parts = off ? partsToRemove({ ...selected, skills: names }, plugin, plugins) : plugin;
      const change = (list: string[], parts: string[]) => (off ? list.filter((i) => !parts.includes(i)) : [...new Set([...list, ...parts])]);
      update({
        skills: change(names, parts.skills),
        mcp_servers: change(selected.mcp_servers, parts.mcp_servers),
        native_tool_groups: change(selected.native_tool_groups, parts.native_tool_groups),
        ...(off ? { critical_skills: selected.critical_skills.filter((s) => !parts.skills.includes(s)) } : {}),
      });
    },
    [selected, plugins, skillNames, mcpAwaitingSetup, update, t],
  );

  const toggleNative = useCallback(
    (id: string) =>
      update((p) => ({
        native_tool_groups: p.native_tool_groups.includes(id)
          ? p.native_tool_groups.filter((s) => s !== id)
          : [...p.native_tool_groups, id],
      })),
    [update],
  );

  /**
   * Adds or removes a profile from the selected profile's sub-agent allowlist.
   * Only edits the draft: nothing is persisted until `save`.
   */
  const toggleSubagent = useCallback(
    (slug: string) =>
      update((p) => ({
        subagents: p.subagents.includes(slug) ? p.subagents.filter((s) => s !== slug) : [...p.subagents, slug],
      })),
    [update],
  );

  const exportOne = useCallback(async () => {
    if (!selected) return;
    try {
      const res = await apiFetch(`${apiBase()}/admin/profiles/${encodeURIComponent(profileSlug(selected))}/export`);
      if (!res.ok) throw new Error(await errorDetail(res));
      download(await res.blob(), `${selected.name.toLowerCase().replace(/\s+/g, "_")}.yaml`);
    } catch (e) {
      setToast({ message: t(`${k}.export_error`, { error: (e as Error).message }), variant: "error" });
    }
  }, [selected, t]);

  const exportAll = useCallback(async () => {
    try {
      const res = await apiFetch(`${apiBase()}/admin/profiles/export/all`);
      if (!res.ok) throw new Error(await errorDetail(res));
      download(await res.blob(), "all_profiles.zip");
    } catch (e) {
      setToast({ message: t(`${k}.export_error`, { error: (e as Error).message }), variant: "error" });
    }
  }, [t]);

  const importFile = useCallback(() => {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = ".yml,.yaml";
    input.onchange = async () => {
      const file = input.files?.[0];
      if (!file) return;
      const form = new FormData();
      form.append("file", file);
      try {
        const res = await apiFetch(`${apiBase()}/admin/profiles/import-preview`, { method: "POST", body: form });
        if (!res.ok) throw new Error(await errorDetail(res));
        const data = normalize(await res.json());
        // By slug, the key the save writes to.
        const duplicate = profiles.some((p) => profileSlug(p) === profileSlug(data));
        mayReplace.current = duplicate ? data.name : null;
        setToast(
          duplicate
            ? { message: t(`${k}.import_duplicate`, { name: data.name }), variant: "warning" }
            : { message: t(`${k}.imported`), variant: "success" },
        );
        open(data, false);
      } catch (e) {
        setToast({ message: t(`${k}.import_error`, { error: (e as Error).message }), variant: "error" });
      }
    };
    input.click();
  }, [profiles, open, t]);

  const generate = useCallback(
    async (prompt: string, canAdd: CanAdd) => {
      if (!prompt.trim()) return false;
      setWizardLoading(true);
      try {
        const res = await apiFetch(`${apiBase()}/admin/profiles/wizard-generate`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ prompt }),
        });
        if (!res.ok) throw new Error(await errorDetail(res));
        const data = await res.json();
        // The wizard proposes what the task needs; the basic plugins come with every new agent, like in `createBlank`.
        const base = starterParts(plugins, canAdd);
        const proposed = wizardParts(data, canAdd);
        open(
          {
            name: data.name || "Wizard Agent",
            description: data.description || "",
            instructions: data.instructions || "",
            skills: [...new Set([...base.skills, ...proposed.skills])],
            critical_skills: base.critical_skills,
            mcp_servers: [...new Set([...base.mcp_servers, ...proposed.mcp_servers])],
            native_tool_groups: [...new Set([...base.native_tool_groups, ...proposed.native_tool_groups])],
            subagents: [],
            llm_provider: null,
            reasoning_level: null,
            dataset_ids: [],
            cite_original_sources: true,
          },
          false,
        );
        setToast({ message: t(`${k}.generated`, { name: data.name || "Agent" }), variant: "success" });
        return true;
      } catch (e) {
        setToast({ message: t(`${k}.generate_error`, { error: (e as Error).message }), variant: "error" });
        return false;
      } finally {
        setWizardLoading(false);
      }
    },
    [open, plugins, t],
  );

  const refine = useCallback(
    async (prompt: string, canAdd: CanAdd) => {
      if (!prompt.trim() || !selected) return false;
      setRefineLoading(true);
      try {
        const res = await apiFetch(`${apiBase()}/admin/profiles/wizard-refine`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ prompt, current_profile: selected }),
        });
        if (!res.ok) throw new Error(await errorDetail(res));
        const data = await res.json();
        const parts = wizardParts(data, canAdd, selected);
        update({
          name: data.name || selected.name,
          description: data.description || selected.description,
          instructions: data.instructions || selected.instructions,
          ...parts,
          // A skill taken out with its plugin cannot stay among those always loaded.
          critical_skills: selected.critical_skills.filter((s) => parts.skills.includes(s) || !selected.skills.includes(s)),
        });
        setToast({ message: t(`${k}.refined`), variant: "success" });
        return true;
      } catch (e) {
        setToast({ message: t(`${k}.refine_error`, { error: (e as Error).message }), variant: "error" });
        return false;
      } finally {
        setRefineLoading(false);
      }
    },
    [selected, update, t],
  );

  return {
    profiles,
    listLoaded,
    selected,
    loadingProfile,
    saving,
    dirty,
    isPersisted,
    toast,
    setToast,
    skills,
    mcpDescriptions,
    mcpAwaitingSetup,
    llmProviders,
    wizardLoading,
    refineLoading,
    select,
    update,
    createBlank,
    save,
    remove,
    discardDraft,
    toggleSkill,
    toggleCritical,
    toggleMcp,
    togglePlugin,
    plugins,
    pluginsState,
    loadPlugins,
    toggleNative,
    toggleSubagent,
    exportOne,
    exportAll,
    importFile,
    generate,
    refine,
  };
}
