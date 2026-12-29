"use client";

/**
 * Create / edit dialog of a personal agent: a live poster on the left, the steps on the right.
 *
 * Role: the only way agents are created and changed in chat-ui. Creating walks through Inizio (example, AI wizard, copy
 * of an agent, empty), Aspetto, Comportamento, Capacità and Modello; editing shows the last four as free tabs. Whatever
 * the start, the agent is created once, at the end (`POST /v1/me/profiles`): closing earlier leaves nothing behind.
 * Editing saves with `PUT` and keeps the dialog open.
 * Items revoked by an administrator are shown by `BlockPicker` and dropped on save, or the backend would refuse them.
 * Look ported from AION Desktop (`ui/src/screens/agents/AgentEditorDialog.tsx`); data and rules are the ones of
 * `src/access/private_profiles.py`. Used by `MyProfilesPanel`.
 */
import { ArrowLeft, Check, Sparkles } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import type { ProfileItem } from "@/components/chat/ProfileSelectorDropdown";
import { isAgentSymbol, isCardColor, lookOf, NEW_AGENT_LOOK, SymbolIcon } from "@/components/poster/look";
import { PosterDialog } from "@/components/poster/PosterDialog";
import {
  createMyProfile,
  fetchCopyDraft,
  fetchLlmProviderOptions,
  looseTools,
  pluginsOf,
  PROFILE_PARTS,
  updateMyProfile,
  wizardGenerate,
  wizardRefine,
  type BuildingBlocks,
  type LlmProviderOption,
  type MyProfile,
  type MyProfileInput,
} from "@/lib/api/my-profiles";
import { useT } from "@/lib/i18n/use-t";
import { applyExample, type AgentExample } from "./agent-examples";
import { BlockPicker } from "./BlockPicker";
import { BehaviorStep, LookStep, StartStep, type RefineState } from "./EditorSteps";
import { describeSaveError } from "./errors";
import { MyProfileLlmSection } from "./MyProfileLlmSection";

/** Steps in order; "start" only when creating. */
const STEPS = ["start", "look", "behavior", "abilities", "model"] as const;
type Step = (typeof STEPS)[number];

/** Items of a new agent cannot be revoked yet. */
const NOTHING_REVOKED = { skills: [], mcp_servers: [], native_tool_groups: [] };

/** Draft of `profile`, or an empty one. */
function formOf(profile: MyProfile | null): MyProfileInput {
  return {
    name: profile?.name ?? "",
    description: profile?.description ?? "",
    instructions: profile?.instructions ?? "",
    skills: profile?.skills ?? [],
    mcp_servers: profile?.mcp_servers ?? [],
    native_tool_groups: profile?.native_tool_groups ?? [],
    llm_provider: profile?.llm_provider ?? null,
    reasoning_level: profile?.reasoning_level ?? null,
    color: profile?.color ?? null,
    symbol: profile?.symbol ?? null,
  };
}

export function AgentEditorDialog({
  profile,
  startWith,
  blocks,
  sources,
  maxInstructions,
  userId,
  token,
  onSaved,
  onClose,
}: {
  /** The agent to edit, or `null` to create one. */
  profile: MyProfile | null;
  /** When creating: example to start from, skipping the first step (first-run posters). */
  startWith?: AgentExample;
  /** What the user's access rules allow them to add. */
  blocks: BuildingBlocks;
  /** Agents the user may copy. */
  sources: ProfileItem[];
  maxInstructions: number;
  userId: string;
  token: string | null;
  /** After every successful save; the caller closes the dialog when `created`. */
  onSaved: (saved: MyProfile, created: boolean) => void;
  onClose: () => void;
}) {
  const t = useT();
  const creating = profile === null;
  const steps: readonly Step[] = creating ? STEPS : STEPS.slice(1);
  /** The agent as last stored: a save keeps the dialog open, so it follows each one. */
  const [stored, setStored] = useState(profile);
  const [form, setForm] = useState<MyProfileInput>(() => (startWith ? { ...formOf(null), ...applyExample(startWith, blocks.plugins, t) } : formOf(profile)));
  const [step, setStep] = useState<Step>(startWith ? "look" : steps[0]);
  /** Furthest step reached while creating: later ones stay disabled until the user gets there. */
  const [reached, setReached] = useState(startWith ? 1 : 0);
  const [nameError, setNameError] = useState(false);
  const nameRef = useRef<HTMLInputElement | null>(null);
  /** The backend is preparing the first draft (wizard or copy). */
  const [preparing, setPreparing] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);
  const [refine, setRefine] = useState<RefineState>({ phase: "idle" });
  /** What the AI replaced, for "Annulla". */
  const beforeRefine = useRef<Partial<MyProfileInput>>({});
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [justSaved, setJustSaved] = useState(false);
  const [providers, setProviders] = useState<LlmProviderOption[]>([]);

  // Models offered in the last step; without the list the step still shows "Predefinito" and the saved value.
  useEffect(() => {
    let alive = true;
    fetchLlmProviderOptions(userId, token)
      .then((rows) => alive && setProviders(rows))
      .catch((err: unknown) => console.error("Failed to load LLM providers", err));
    return () => {
      alive = false;
    };
  }, [userId, token]);

  // Colour and symbol of the poster: the draft's, else the ones the stored agent has in the grid.
  const fallback = stored ? lookOf(stored) : NEW_AGENT_LOOK;
  const color = isCardColor(form.color) ? form.color : fallback.color;
  const symbol = isAgentSymbol(form.symbol) ? form.symbol : fallback.symbol;

  const writing = refine.phase === "writing";
  const tooLong = form.instructions.length > maxInstructions;
  // An AI draft on its way counts as unsaved work: closing would throw it away.
  const dirty = JSON.stringify(form) !== JSON.stringify(formOf(stored)) || writing || preparing;

  const change = useCallback((patch: Partial<MyProfileInput>) => {
    setForm((f) => ({ ...f, ...patch }));
    setJustSaved(false);
    if (patch.name?.trim()) setNameError(false);
    // After any other change "Annulla" could undo the user's own work.
    setRefine((r) => (r.phase === "writing" ? r : { phase: "idle" }));
  }, []);

  const goTo = (next: Step) => {
    // The name is asked where it is typed, not at the end of the walk.
    if (step !== "start" && steps.indexOf(next) > steps.indexOf("look") && !form.name.trim()) {
      setStep("look");
      setNameError(true);
      nameRef.current?.focus();
      return;
    }
    setStep(next);
    setReached((r) => Math.max(r, steps.indexOf(next)));
  };

  /** Start from a draft: whatever was chosen before is replaced. */
  const begin = (draft: Partial<MyProfileInput>) => {
    setForm({ ...formOf(null), ...draft });
    setRefine({ phase: "idle" });
    setStep("look");
    setReached((r) => Math.max(r, 1));
  };

  /** Start from a draft the backend prepares. */
  const prepare = async (request: () => Promise<Partial<MyProfileInput>>) => {
    setPreparing(true);
    setStartError(null);
    try {
      begin(await request());
    } catch (err) {
      setStartError(describeSaveError(err, t));
    } finally {
      setPreparing(false);
    }
  };

  /** "Migliora con l'AI": applies the wizard's draft, to be reviewed and saved by the user. */
  const improve = async (request: string): Promise<boolean> => {
    setRefine({ phase: "writing" });
    try {
      // The backend needs a name to describe the agent to the model.
      const draft = await wizardRefine(userId, request || t("agents_ui.improve_request"), form, token);
      beforeRefine.current = {
        description: form.description,
        instructions: form.instructions,
        skills: form.skills,
        mcp_servers: form.mcp_servers,
        native_tool_groups: form.native_tool_groups,
      };
      // Content only: name, look and model stay the user's.
      setForm((f) => ({
        ...f,
        description: draft.description,
        instructions: draft.instructions,
        skills: draft.skills,
        mcp_servers: draft.mcp_servers,
        native_tool_groups: draft.native_tool_groups,
      }));
      setJustSaved(false);
      setRefine({ phase: "done" });
      return true;
    } catch (err) {
      setRefine({ phase: "failed", message: describeSaveError(err, t) });
      return false;
    }
  };

  const save = async () => {
    // Saving now would store the old text while the new one is about to appear.
    if (saving || writing) return;
    if (!form.name.trim()) {
      setStep("look");
      setNameError(true);
      return;
    }
    if (tooLong) return setStep("behavior");
    setSaving(true);
    setSaveError(null);
    const body = { ...form, name: form.name.trim() };
    if (stored) {
      for (const part of PROFILE_PARTS) body[part] = form[part].filter((id) => !stored.unavailable[part].includes(id));
    } else {
      // The look shown while creating is the one the agent keeps.
      body.color = color;
      body.symbol = symbol;
    }
    try {
      const saved = stored ? await updateMyProfile(userId, stored.slug, body, token) : await createMyProfile(userId, body, token);
      if (stored) {
        setStored(saved);
        setForm(formOf(saved));
        setRefine({ phase: "idle" });
        setJustSaved(true);
      }
      setSaving(false);
      onSaved(saved, creating);
    } catch (err) {
      setSaveError(describeSaveError(err, t));
      setSaving(false);
    }
  };

  const index = steps.indexOf(step);
  const last = index === steps.length - 1;
  const abilities = pluginsOf(form, blocks.plugins).length + looseTools(form.native_tool_groups, blocks.plugins).length;

  return (
    <PosterDialog
      label={creating ? t("myProfilesPage.new") : t("myProfilesPage.edit_title", { name: profile.name })}
      color={color}
      dirty={dirty}
      busy={saving}
      onClose={onClose}
      // Enter in a field moves on while creating and saves while editing, like the main button.
      onSubmit={() => {
        if (step === "start") return;
        if (creating && !last) goTo(steps[index + 1]);
        else if (dirty) void save();
      }}
      poster={
        <>
          <SymbolIcon symbol={symbol} className="big" />
          <h2>{form.name.trim() || t("agents_ui.preview_name")}</h2>
          {form.description.trim() ? <p>{form.description}</p> : null}
          <p className="kn">
            <Sparkles aria-hidden />
            {t("myProfilesPage.count_plugins", { count: abilities })}
          </p>
        </>
      }
      bar={
        <ol aria-label={t("cards.steps")}>
          {steps.map((s, i) => (
            <li key={s}>
              <button type="button" aria-current={step === s ? "step" : undefined} disabled={creating && i > reached} onClick={() => goTo(s)}>
                {creating && i < index ? <Check aria-hidden /> : null}
                {t(`agents_ui.step_${s}`)}
              </button>
            </li>
          ))}
        </ol>
      }
      // The first step has no footer: choosing where to start moves on.
      footer={
        step === "start" ? undefined : (
          <>
            {saveError ? (
              <p role="alert" style={{ color: "hsl(var(--dt))" }}>
                {saveError}
              </p>
            ) : justSaved ? (
              <p role="status">{t("agents_ui.saved")}</p>
            ) : writing && step !== "behavior" ? (
              // On the other steps nothing else tells why saving is off.
              <p>{t("agents_ui.improving")}</p>
            ) : null}
            {creating ? (
              <button type="button" className="ag-btn q" onClick={() => setStep(steps[index - 1])}>
                <ArrowLeft aria-hidden />
                {t("cards.back")}
              </button>
            ) : null}
            {creating && !last ? (
              <button type="submit" className="ag-btn pri">
                {t("cards.next")}
              </button>
            ) : (
              <button type="submit" className="ag-btn pri" disabled={saving || writing || tooLong || !dirty}>
                {saving ? t("myProfilesPage.saving") : creating ? t("agents_ui.create") : t("myProfilesPage.save")}
              </button>
            )}
          </>
        )
      }
    >
      {step === "start" ? (
        <StartStep
          sources={sources}
          busy={preparing}
          error={startError}
          onExample={(ex) => begin(applyExample(ex, blocks.plugins, t))}
          onDescribe={(prompt) => void prepare(() => wizardGenerate(userId, prompt, token))}
          onCopy={(slug) =>
            void prepare(async () => {
              const draft = await fetchCopyDraft(userId, slug, token);
              return { ...draft, name: t("myProfilesPage.copy_name", { name: draft.name }) };
            })
          }
          onScratch={() => goTo("look")}
        />
      ) : null}
      {step === "look" ? <LookStep form={form} onChange={change} nameError={nameError} nameRef={nameRef} color={color} symbol={symbol} /> : null}
      {step === "behavior" ? (
        <BehaviorStep
          instructions={form.instructions}
          max={maxInstructions}
          onChange={(instructions) => change({ instructions })}
          refine={refine}
          onRefine={improve}
          onUndo={() => change(beforeRefine.current)}
        />
      ) : null}
      {step === "abilities" ? (
        <>
          <h2>{t("agents_ui.abilities_title")}</h2>
          <p>
            {t("agents_ui.abilities_text")}
            {blocks.mcp_servers.length > 0 ? ` ${t("myProfilesPage.section_mcp_hint")}` : null}
          </p>
          <BlockPicker blocks={blocks} lists={form} unavailable={stored?.unavailable ?? NOTHING_REVOKED} onChange={change} />
        </>
      ) : null}
      {step === "model" ? (
        <>
          <h2>{t("agents_ui.model_title")}</h2>
          <p>{t("agents_ui.model_text")}</p>
          <MyProfileLlmSection provider={form.llm_provider ?? null} reasoning={form.reasoning_level ?? null} providers={providers} onChange={change} />
        </>
      ) : null}
    </PosterDialog>
  );
}
