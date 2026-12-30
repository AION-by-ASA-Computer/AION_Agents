"use client";

/**
 * "Autorizzazioni" table of the group rules (Phase 6): one row per resource,
 * grouped in sections (Agenti, Canali, Utenti, Piattaforma), with two fixed
 * columns. "Pannello admin" holds the admin-panel permission
 * (`admin_section`), "Chat" the chat-ui feature (`chat_feature`) of the same
 * resource; "—" where the resource has no permission in that panel.
 *
 * Shared by the rule editor (`RulesTabs`, each cell a Vietato / Nessuno /
 * Concesso control) and the read-only effective-access view of
 * `UserAccessDialog` (each cell the outcome with the groups behind it): the
 * caller renders the cells, this component owns layout, labels and the
 * per-cell descriptions (`admin_groups.authz.<row>.name|admin|chat`).
 */

import type { ReactNode } from "react";
import { Info } from "lucide-react";
import { PANEL_ICON, ROW_ICON, SECTION_ICON } from "./icons";
import { AUTHZ_SECTIONS, k, type Catalog, type T } from "./shared";

/** Resource type of one column of the table. */
export type AuthzType = "admin_section" | "chat_feature";

/** One cell of a row: the rule id and its description. */
export interface AuthzCell {
  id: string;
  description: string;
}

/** A row ready to render: translated name and the cells that exist. */
export interface AuthzViewRow {
  key: string;
  name: string;
  admin?: AuthzCell;
  chat?: AuthzCell;
  /** Older permission (`AUTHZ_SECTIONS`): callers show it only where it is in use. */
  legacy?: boolean;
}

/** A section of rows with its translated title. */
export interface AuthzViewSection {
  id: string;
  title: string;
  rows: AuthzViewRow[];
}

/**
 * Sections and rows of the table for one catalogue, after search and filter.
 * A cell exists only for ids the catalogue knows (the backend refuses unknown
 * ids); catalogue ids not mapped in `AUTHZ_SECTIONS` (a newer backend) are
 * listed in an extra "Altro" section with the catalogue's names.
 *
 * @param query  case-insensitive search on names and cell descriptions
 * @param keep   optional extra filter on a row (e.g. "only rows with a rule")
 */
export function authzSections(catalog: Catalog, t: T, query = "", keep?: (row: AuthzViewRow) => boolean): AuthzViewSection[] {
  const known = {
    admin_section: new Map(catalog.admin_section.map((o) => [o.id, o])),
    chat_feature: new Map(catalog.chat_feature.map((o) => [o.id, o])),
  };
  const mapped = {
    admin_section: new Set<string>(),
    chat_feature: new Set<string>(),
  };

  const sections: AuthzViewSection[] = AUTHZ_SECTIONS.map((s) => ({
    id: s.id,
    title: t(`${k}.authz.sections.${s.id}`),
    rows: s.rows.map((r) => {
      const row: AuthzViewRow = {
        key: r.id,
        name: t(`${k}.authz.${r.id}.name`),
        legacy: r.legacy,
      };
      if (r.admin && known.admin_section.has(r.admin)) {
        mapped.admin_section.add(r.admin);
        row.admin = { id: r.admin, description: t(`${k}.authz.${r.id}.admin`) };
      }
      if (r.chat && known.chat_feature.has(r.chat)) {
        mapped.chat_feature.add(r.chat);
        row.chat = { id: r.chat, description: t(`${k}.authz.${r.id}.chat`) };
      }
      return row;
    }),
  }));

  // Ids the backend knows but this UI does not map yet: still editable.
  const other: AuthzViewRow[] = [];
  for (const rt of ["admin_section", "chat_feature"] as const) {
    for (const o of catalog[rt]) {
      if (mapped[rt].has(o.id)) continue;
      const cell = { id: o.id, description: o.description || "" };
      other.push({
        key: `${rt}:${o.id}`,
        name: o.name || o.id,
        ...(rt === "admin_section" ? { admin: cell } : { chat: cell }),
      });
    }
  }
  if (other.length)
    sections.push({
      id: "other",
      title: t(`${k}.authz.sections.other`),
      rows: other,
    });

  const q = query.trim().toLowerCase();
  return sections
    .map((s) => ({
      ...s,
      rows: s.rows.filter((r) => {
        if (!r.admin && !r.chat) return false;
        if (keep && !keep(r)) return false;
        return !q || [r.name, r.admin?.description, r.chat?.description].some((v) => (v || "").toLowerCase().includes(q));
      }),
    }))
    .filter((s) => s.rows.length > 0);
}

/** Visible ids of one column, for the bulk actions of that column. */
export function columnIds(sections: AuthzViewSection[], rt: AuthzType): string[] {
  const key = rt === "admin_section" ? "admin" : "chat";
  return sections.flatMap((s) => s.rows.map((r) => r[key]?.id).filter((id): id is string => !!id));
}

/** Column layout: resource name, then the two fixed panel columns (each with a leading divider). */
const GRID = "md:grid-cols-[minmax(0,1fr)_17rem_17rem]";

/**
 * @param sections   output of `authzSections`
 * @param renderCell renders the control / outcome of one existing cell
 * @param header     optional extra content next to each column title (e.g. bulk actions)
 */
export function AuthzTable({
  sections,
  renderCell,
  header,
  t,
}: {
  sections: AuthzViewSection[];
  renderCell: (rt: AuthzType, cell: AuthzCell, rowName: string) => ReactNode;
  header?: (rt: AuthzType) => ReactNode;
  t: T;
}) {
  const columns: { rt: AuthzType; key: "admin" | "chat"; label: string }[] = [
    { rt: "admin_section", key: "admin", label: t(`${k}.authz.col_admin`) },
    { rt: "chat_feature", key: "chat", label: t(`${k}.authz.col_chat`) },
  ];
  // Both panel columns open with a divider: same resource, two separate permissions.
  const colCls = "md:border-l md:border-border/50 md:pl-4";

  return (
    // overflow-clip (not hidden) keeps the rounded corners without becoming a
    // scroll container, so the header below can stick to the caller's scroll area.
    <div role="table" aria-label={t(`${k}.types.admin_section.tab`)} className="overflow-clip rounded-2xl border border-border/70 bg-card">
      {/* Column titles (desktop), sticky while the rows scroll; on phones every cell carries its own label. */}
      <div role="row" className={`sticky top-0 z-10 hidden items-center gap-4 border-b border-border/60 bg-card/95 px-4 py-2.5 backdrop-blur-sm md:grid ${GRID}`}>
        <span role="columnheader" className="text-xs font-medium text-muted-foreground">
          {t(`${k}.authz.col_resource`)}
        </span>
        {columns.map((c) => {
          const Icon = PANEL_ICON[c.rt];
          return (
            <span key={c.rt} role="columnheader" className={`flex items-center justify-between gap-2 ${colCls}`}>
              <span className="inline-flex items-center gap-2 text-xs font-semibold text-foreground">
                <span aria-hidden className="grid h-6 w-6 place-items-center rounded-lg bg-secondary ring-1 ring-inset ring-border/70">
                  <Icon className="h-3.5 w-3.5" />
                </span>
                {c.label}
              </span>
              {header?.(c.rt)}
            </span>
          );
        })}
      </div>

      {sections.map((s) => {
        const SectionIcon = SECTION_ICON[s.id] ?? SECTION_ICON.other;
        return (
          <div key={s.id} role="rowgroup">
            <div role="row" className="flex items-center gap-2 border-b border-border/50 bg-secondary/50 px-4 py-1.5">
              <SectionIcon className="h-3.5 w-3.5 text-muted-foreground" aria-hidden />
              <span role="cell" className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                {s.title}
              </span>
            </div>
            {s.rows.map((r) => {
              const RowIcon = ROW_ICON[r.key] ?? SECTION_ICON.other;
              return (
                <div
                  key={r.key}
                  role="row"
                  className={`grid grid-cols-1 gap-x-4 gap-y-3 border-b border-border/40 px-4 py-3.5 transition-colors duration-200 last:border-b-0 hover:bg-secondary/25 ${GRID}`}
                >
                  <span role="rowheader" className="flex min-w-0 items-center gap-3 self-center text-sm font-medium">
                    <span aria-hidden className="grid h-8 w-8 shrink-0 place-items-center rounded-xl bg-secondary text-muted-foreground ring-1 ring-inset ring-border/70">
                      <RowIcon className="h-4 w-4" />
                    </span>
                    <span className="min-w-0">{r.name}</span>
                  </span>
                  {columns.map((c) => {
                    const cell = r[c.key];
                    const Icon = PANEL_ICON[c.rt];
                    return (
                      <div key={c.rt} role="cell" className={`flex min-w-0 flex-col gap-1.5 ${colCls}`}>
                        <span className="inline-flex items-center gap-1.5 text-[11px] font-medium text-muted-foreground md:hidden">
                          <Icon className="h-3 w-3" aria-hidden />
                          {c.label}
                        </span>
                        {cell ? (
                          <>
                            {renderCell(c.rt, cell, r.name)}
                            {cell.description && <span className="text-[11px] leading-snug text-muted-foreground">{cell.description}</span>}
                          </>
                        ) : (
                          <span className="flex h-9 items-center text-sm text-muted-foreground/70" title={t(`${k}.authz.not_available`)}>
                            —<span className="sr-only"> {t(`${k}.authz.not_available`)}</span>
                          </span>
                        )}
                      </div>
                    );
                  })}
                </div>
              );
            })}
          </div>
        );
      })}
    </div>
  );
}

/** Explanation shown above the table: two panels, scoped admin permissions, common pages. */
export function AuthzIntro({ t }: { t: T }) {
  return (
    <div className="flex shrink-0 gap-3 rounded-2xl border border-border/60 bg-secondary/40 px-4 py-3 text-xs leading-relaxed text-muted-foreground">
      <Info className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
      <div className="flex flex-col gap-1">
        <p>{t(`${k}.authz.intro`)}</p>
        <p>{t(`${k}.authz.common_pages`)}</p>
      </div>
    </div>
  );
}
