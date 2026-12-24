"use client";

/**
 * Release modals of the admin panel (mounted in AppShell), one at a time:
 *
 * 1. "What's new": after an update, the notes of the installed version, once.
 * 2. "Update available" (super-admin only): what the new versions bring, with
 *    "Update now" (opens `UpdateConfirmDialog`), once per target version; the
 *    banner stays as the reminder afterwards.
 *
 * "Seen" is kept in localStorage, per browser.
 * API: src/api/release_notes.py.
 */

import { useEffect, useState } from "react";
import { ArrowUpCircle, ExternalLink, Sparkles } from "lucide-react";
import { apiBase } from "@/lib/api";
import { apiFetch } from "@/lib/api/headers";
import { Dialog } from "@/components/profiles/Dialog";
import { Markdown } from "@/components/Markdown";
import { ghostBtn, solidBtn } from "@/components/ui/classes";
import { UpdateConfirmDialog } from "@/components/update/UpdateConfirmDialog";
import { getLocale } from "@/lib/i18n/i18n-store";
import { useT } from "@/lib/i18n/use-t";

const SEEN_CURRENT_KEY = "aion_admin_whats_new_seen";
const SEEN_UPDATE_KEY = "aion_admin_update_modal_seen";
const UPGRADE_DOCS_URL =
  "https://raw.githubusercontent.com/AION-by-ASA-Computer/AION_Agent/main/docs/opensource/releases.md";

type Notes = {
  version: string;
  title: string;
  intro: string;
  highlights: string;
  upgrade: string;
  url: string;
};

type Pending =
  | { kind: "current"; releases: Notes[] }
  | { kind: "available"; releases: Notes[]; canUpdate: boolean };

/** Blocked storage counts as "seen": better no modal than one on every page load. */
function seen(key: string): string | null {
  try {
    return localStorage.getItem(key) ?? "";
  } catch {
    return null;
  }
}

function markSeen(key: string, version: string): void {
  try {
    localStorage.setItem(key, version);
  } catch {
    // Storage blocked: `seen` already suppresses the modal.
  }
}

async function getJson<T>(path: string): Promise<T | null> {
  try {
    const res = await apiFetch(`${apiBase()}${path}`);
    return res.ok ? ((await res.json()) as T) : null;
  } catch {
    return null;
  }
}

async function nextModal(isSuperadmin: boolean): Promise<Pending | null> {
  // Notes exist in Italian and English only; other UI languages get English.
  const lang = getLocale() === "it" ? "it" : "en";

  const current = await getJson<{ version: string; notes: Notes | null }>(`/release-notes/current?lang=${lang}`);
  const seenCurrent = seen(SEEN_CURRENT_KEY);
  if (current?.notes && seenCurrent !== null && seenCurrent !== current.version) {
    return { kind: "current", releases: [current.notes] };
  }

  if (!isSuperadmin) return null;
  const check = await getJson<{ latest: string; update_available: boolean; self_update_supported?: boolean }>(
    "/admin/version-check",
  );
  const seenUpdate = seen(SEEN_UPDATE_KEY);
  if (!check?.update_available || seenUpdate === null || seenUpdate === check.latest) return null;
  const notes = await getJson<{ releases: Notes[] }>(`/admin/release-notes/available?lang=${lang}`);
  return {
    kind: "available",
    releases: notes?.releases ?? [],
    canUpdate: Boolean(check.self_update_supported),
  };
}

export function ReleaseModals({ isSuperadmin }: { isSuperadmin: boolean }) {
  const t = useT();
  const [pending, setPending] = useState<Pending | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);

  useEffect(() => {
    let active = true;
    void nextModal(isSuperadmin).then((p) => active && setPending(p));
    return () => {
      active = false;
    };
  }, [isSuperadmin]);

  if (confirmOpen) return <UpdateConfirmDialog onClose={() => setConfirmOpen(false)} />;
  if (!pending) return null;

  const newest = pending.releases[0];
  const isUpdate = pending.kind === "available";

  const close = () => {
    if (pending.kind === "current") {
      markSeen(SEEN_CURRENT_KEY, pending.releases[0].version);
      // An update may be available too: show it next, not on top.
      setPending(null);
      void nextModal(isSuperadmin).then(setPending);
    } else {
      // Without notes the version is unknown here; the check answers it again.
      void getJson<{ latest: string }>("/admin/version-check").then((c) => c && markSeen(SEEN_UPDATE_KEY, c.latest));
      setPending(null);
    }
  };

  const title = isUpdate
    ? newest
      ? t("update.modal.available_title", { version: newest.version })
      : t("update.banner.title_local")
    : t("update.modal.current_title", { version: newest.version });

  return (
    <Dialog
      title={title}
      closeLabel={t("update.modal.close")}
      onClose={close}
      icon={isUpdate ? <ArrowUpCircle /> : <Sparkles />}
      className="max-w-2xl"
    >
      <div className="flex flex-col gap-5">
        <div className="flex max-h-[min(55dvh,32rem)] flex-col gap-6 overflow-y-auto pr-1 text-sm">
          {pending.releases.map((r) => (
            <section key={r.version} className="prose-chat flex flex-col gap-2">
              {r.title && (
                <h3 className="font-semibold">
                  {pending.releases.length > 1 ? `${r.version} · ` : ""}
                  {r.title}
                </h3>
              )}
              {r.intro && <Markdown text={r.intro} />}
              {r.highlights && <Markdown text={r.highlights} />}
              {r.upgrade && (
                <>
                  <h4 className="mt-2 font-semibold">{t("update.modal.upgrade_heading")}</h4>
                  <Markdown text={r.upgrade} />
                </>
              )}
              <a
                href={r.url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-xs text-muted-foreground underline underline-offset-2 hover:text-foreground"
              >
                {t("update.modal.all_changes", { version: r.version })}
                <ExternalLink className="h-3 w-3" aria-hidden />
              </a>
            </section>
          ))}
        </div>

        <div className="flex justify-end gap-2">
          <button type="button" className={isUpdate ? ghostBtn : solidBtn} onClick={close}>
            {isUpdate ? t("update.modal.later") : t("update.modal.got_it")}
          </button>
          {pending.kind === "available" &&
            (pending.canUpdate ? (
              <button
                type="button"
                className={solidBtn}
                onClick={() => {
                  close();
                  setConfirmOpen(true);
                }}
              >
                {t("update.banner.update_now")}
              </button>
            ) : (
              <a href={UPGRADE_DOCS_URL} target="_blank" rel="noopener noreferrer" className={solidBtn}>
                {t("update.banner.how_to")}
              </a>
            ))}
        </div>
      </div>
    </Dialog>
  );
}
