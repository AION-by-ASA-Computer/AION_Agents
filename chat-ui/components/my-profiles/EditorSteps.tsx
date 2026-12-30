"use client";

/**
 * Panels of the agent editor (`AgentEditorDialog`), one per step: Inizio, Aspetto, Comportamento.
 *
 * Role: presentational pieces driven by the draft the dialog owns; they keep only what is purely visual (which way of
 * starting is open, the text being typed for the AI). "Capacità" is `BlockPicker`, "Modello" is `MyProfileLlmSection`.
 * Look ported from AION Desktop (`ui/src/screens/agents/EditorSteps.tsx`); the ways of starting are the ones of this
 * backend: an example, the AI wizard, a copy of an agent, or an empty one.
 */
import { ChevronDown, ChevronRight, Copy, Loader2, Plus, Sparkles, TriangleAlert, type LucideIcon } from "lucide-react";
import { useState, type RefObject } from "react";

import { ProfileSelectorDropdown, type ProfileItem } from "@/components/chat/ProfileSelectorDropdown";
import { ColorPicker } from "@/components/poster/ColorPicker";
import { colorStyle, PICKABLE_SYMBOLS, SymbolIcon } from "@/components/poster/look";
import { arrowKeys } from "@/components/poster/radio-keys";
import type { MyProfileInput } from "@/lib/api/my-profiles";
import { useT } from "@/lib/i18n/use-t";
import type { AgentSymbol, CardColor } from "@/lib/look";
import { EXAMPLES, type AgentExample } from "./agent-examples";

/** Limits of the backend (`MAX_NAME`, `MAX_DESCRIPTION` in `src/access/private_profiles.py`, wizard prompt). */
const LIMITS = { name: 128, description: 1000, prompt: 4000 };

/** Failed operation, inside a step. */
function StepError({ text }: { text: string }) {
  return (
    <p role="alert" className="ag-err">
      <TriangleAlert aria-hidden />
      {text}
    </p>
  );
}

/**
 * Inizio: where the new agent comes from. Every way ends in the same editor with the draft filled in; nothing is
 * saved here.
 */
export function StartStep({
  sources,
  busy,
  error,
  onExample,
  onDescribe,
  onCopy,
  onScratch,
}: {
  /** Agents the user may copy (allowed global ones and their own). */
  sources: ProfileItem[];
  /** A draft is being prepared by the backend. */
  busy: boolean;
  error: string | null;
  onExample: (example: AgentExample) => void;
  /** Ask the AI wizard for a draft from this description. */
  onDescribe: (prompt: string) => void;
  onCopy: (slug: string) => void;
  onScratch: () => void;
}) {
  const t = useT();
  const [open, setOpen] = useState<"describe" | "copy" | null>(null);
  const [prompt, setPrompt] = useState("");
  const [source, setSource] = useState(sources[0]?.slug ?? "");

  /** Row that opens its own fields below. */
  const row = (id: "describe" | "copy", Icon: LucideIcon) => (
    <button type="button" className="ag-ze" aria-expanded={open === id} disabled={busy} onClick={() => setOpen(open === id ? null : id)}>
      <Icon aria-hidden />
      {t(`agents_ui.start_${id}`)}
      <small>{t(`agents_ui.start_${id}_hint`)}</small>
      {open === id ? <ChevronDown aria-hidden /> : <ChevronRight aria-hidden />}
    </button>
  );

  return (
    <>
      <h2>{t("agents_ui.start_title")}</h2>
      <p>{t("agents_ui.start_text")}</p>
      <ul className="ag-st">
        {EXAMPLES.map((ex) => (
          <li key={ex.id}>
            <button type="button" className="ag-ps" style={colorStyle(ex.color)} disabled={busy} onClick={() => onExample(ex)}>
              <SymbolIcon symbol={ex.symbol} className="big" />
              <b className="t">{t(`agents_ui.examples.${ex.id}.title`)}</b>
              <span>{t(`agents_ui.examples.${ex.id}.short`)}</span>
            </button>
          </li>
        ))}
      </ul>

      {row("describe", Sparkles)}
      {open === "describe" ? (
        <div className="po-open">
          <label className="ag-f">
            <b>{t("myProfilesPage.wizard_prompt_label")}</b>
            <textarea
              autoFocus
              className="ag-in"
              rows={4}
              value={prompt}
              maxLength={LIMITS.prompt}
              readOnly={busy}
              placeholder={t("myProfilesPage.wizard_prompt_placeholder")}
              onChange={(e) => setPrompt(e.target.value)}
            />
          </label>
          <button type="button" className="ag-btn pri" disabled={busy || !prompt.trim()} onClick={() => onDescribe(prompt.trim())}>
            {busy ? <Loader2 className="animate-spin" aria-hidden /> : <Sparkles aria-hidden />}
            {busy ? t("myProfilesPage.wizard_generating") : t("agents_ui.prepare")}
          </button>
          {error ? <StepError text={error} /> : null}
        </div>
      ) : null}

      {sources.length > 0 ? row("copy", Copy) : null}
      {open === "copy" ? (
        <div className="po-open">
          <ProfileSelectorDropdown profiles={sources} value={source} onChange={setSource} label={t("myProfilesPage.copy_from")} />
          <button type="button" className="ag-btn pri" disabled={busy || !source} onClick={() => onCopy(source)}>
            {busy ? <Loader2 className="animate-spin" aria-hidden /> : <Copy aria-hidden />}
            {t("agents_ui.copy")}
          </button>
          {error ? <StepError text={error} /> : null}
        </div>
      ) : null}

      <button type="button" className="ag-ze" disabled={busy} onClick={onScratch}>
        <Plus aria-hidden />
        {t("agents_ui.scratch")}
        <small>{t("agents_ui.scratch_hint")}</small>
        <ChevronRight aria-hidden />
      </button>
    </>
  );
}

/** Aspetto: name, purpose, colour and symbol. */
export function LookStep({
  form,
  onChange,
  nameError,
  nameRef,
  color,
  symbol,
}: {
  form: MyProfileInput;
  onChange: (patch: Partial<MyProfileInput>) => void;
  /** The user tried to go on without a name: show the message and mark the field. */
  nameError: boolean;
  nameRef: RefObject<HTMLInputElement | null>;
  /** What the poster is drawn with: the draft's choice, or the default of an agent that never chose. */
  color: CardColor;
  symbol: AgentSymbol;
}) {
  const t = useT();
  return (
    <>
      <h2>{t("agents_ui.look_title")}</h2>
      <p>{t("agents_ui.look_text")}</p>
      <label className="ag-f">
        <b>{t("myProfilesPage.field_name")}</b>
        <input
          ref={nameRef}
          autoFocus
          className="ag-in"
          value={form.name}
          maxLength={LIMITS.name}
          placeholder={t("myProfilesPage.name_placeholder")}
          aria-invalid={nameError}
          aria-describedby={nameError ? "ag-name-err" : undefined}
          onChange={(e) => onChange({ name: e.target.value })}
        />
        {nameError ? (
          <span className="ag-err" id="ag-name-err">
            <TriangleAlert aria-hidden />
            {t("agents_ui.name_error")}
          </span>
        ) : null}
      </label>
      <label className="ag-f">
        <b>{t("agents_ui.purpose")}</b>
        <small>{t("agents_ui.purpose_hint")}</small>
        <textarea
          className="ag-in"
          rows={3}
          value={form.description}
          maxLength={LIMITS.description}
          placeholder={t("agents_ui.purpose_placeholder")}
          onChange={(e) => onChange({ description: e.target.value })}
        />
      </label>
      <div className="ag-pk">
        <fieldset>
          <span className="ag-lb" id="ag-lc">
            {t("cards.color")}
          </span>
          <ColorPicker value={color} onChange={(c) => onChange({ color: c })} labelledBy="ag-lc" />
        </fieldset>
        <fieldset style={colorStyle(color)}>
          <span className="ag-lb" id="ag-ls">
            {t("agents_ui.symbol")}
          </span>
          <div className="ag-sys" role="radiogroup" aria-labelledby="ag-ls" onKeyDown={arrowKeys}>
            {PICKABLE_SYMBOLS.map((s, i) => {
              const checked = symbol === s;
              // A symbol outside the offered list leaves the first one reachable with Tab.
              const tabbable = checked || (!PICKABLE_SYMBOLS.includes(symbol) && i === 0);
              return (
                <button
                  key={s}
                  type="button"
                  role="radio"
                  aria-checked={checked}
                  tabIndex={tabbable ? 0 : -1}
                  aria-label={t(`agents_ui.symbols.${s}`)}
                  title={t(`agents_ui.symbols.${s}`)}
                  onClick={() => onChange({ symbol: s })}
                >
                  <SymbolIcon symbol={s} />
                </button>
              );
            })}
          </div>
        </fieldset>
      </div>
    </>
  );
}

/** Outcome of "Migliora con l'AI", kept by the dialog so it survives a change of step. */
export type RefineState = { phase: "idle" | "writing" | "done" } | { phase: "failed"; message: string };

/**
 * Comportamento: the instructions, and a request to the AI wizard to improve them. The wizard may also update the
 * description and the plugins, which the message says; "Annulla" puts back everything it changed.
 */
export function BehaviorStep({
  instructions,
  max,
  onChange,
  refine,
  onRefine,
  onUndo,
}: {
  instructions: string;
  /** Limit set by the administrator (`limits.max_instructions`). */
  max: number;
  onChange: (instructions: string) => void;
  refine: RefineState;
  /** @param request what to change; empty asks for a general improvement */
  onRefine: (request: string) => Promise<boolean>;
  onUndo: () => void;
}) {
  const t = useT();
  const [request, setRequest] = useState("");
  const writing = refine.phase === "writing";
  const length = instructions.length;
  const over = length > max;

  const run = async () => {
    if (!writing && (await onRefine(request.trim()))) setRequest("");
  };

  return (
    <>
      <h2>{t("agents_ui.behavior_title")}</h2>
      <p>{t("agents_ui.behavior_text")}</p>
      <textarea
        autoFocus
        className="ag-in tall"
        value={instructions}
        readOnly={writing}
        aria-busy={writing}
        aria-label={t("myProfilesPage.tab_instructions")}
        aria-describedby="ag-count"
        aria-invalid={over}
        placeholder={t("myProfilesPage.instructions_placeholder")}
        onChange={(e) => onChange(e.target.value)}
      />
      {/* No maxLength on purpose: a long paste is kept so the user can shorten it. Shown only near the limit. */}
      <p id="ag-count" className={`ag-cnt${over ? " bad" : ""}`}>
        {length > max * 0.8 ? t(over ? "agents_ui.counter_over" : "agents_ui.counter", { count: length.toLocaleString(), max: max.toLocaleString() }) : null}
      </p>
      <div className="po-row" style={{ marginTop: 8 }}>
        <input
          className="ag-in"
          value={request}
          maxLength={LIMITS.prompt}
          readOnly={writing}
          aria-label={t("agents_ui.improve_label")}
          placeholder={t("myProfilesPage.wizard_refine_placeholder")}
          onChange={(e) => setRequest(e.target.value)}
          onKeyDown={(e) => {
            if (e.key !== "Enter") return;
            // Enter here sends the request; it must not save or move on.
            e.preventDefault();
            if (request.trim()) void run();
          }}
        />
        <button type="button" className="ag-btn" disabled={writing || over || (!request.trim() && !instructions.trim())} onClick={() => void run()}>
          {writing ? <Loader2 className="animate-spin" aria-hidden /> : <Sparkles aria-hidden />}
          {t("agents_ui.improve")}
        </button>
      </div>
      <div className="ag-wri" style={{ margin: "10px 0 0" }}>
        {/* Always mounted: screen readers only announce changes of a live region that was already there. */}
        <div role="status">
          {writing ? t("agents_ui.improving") : null}
          {refine.phase === "done" ? (
            <>
              {t("agents_ui.improved")}
              <button type="button" className="ag-lnk" onClick={onUndo}>
                {t("agents_ui.undo")}
              </button>
            </>
          ) : null}
        </div>
        {refine.phase === "failed" ? <StepError text={refine.message} /> : null}
      </div>
    </>
  );
}
