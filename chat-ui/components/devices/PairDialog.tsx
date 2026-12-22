"use client";

/**
 * "Add a device": shows the one-time pairing link as a QR code drawn in the
 * browser (the link holds the code, so it never goes to a QR service) with the
 * time left. The panel closes it when the new device shows up. `PairingQr` is
 * also a step of the one-step connection (`ConnectDialog`).
 */

import { useEffect, useMemo, useState } from "react";
import { Check, Copy, Loader2, RefreshCw } from "lucide-react";
import qrcode from "qrcode-generator";

import { Dialog, outlineBtn, solidBtn } from "@/components/settings/ui";
import type { PairingCode } from "@/lib/devices/api";
import { formatCountdown, secondsLeft } from "@/lib/devices/model";
import { useT } from "@/lib/i18n/use-t";

/** Four light modules around the code, always black on white so phones can read it. */
const QUIET = 4;

function QrCode({ value, label }: { value: string; label: string }) {
  const { size, path } = useMemo(() => {
    const qr = qrcode(0, "M");
    qr.addData(value);
    qr.make();
    const count = qr.getModuleCount();
    let d = "";
    for (let row = 0; row < count; row++) {
      for (let col = 0; col < count; col++) {
        if (qr.isDark(row, col)) d += `M${col + QUIET} ${row + QUIET}h1v1h-1z`;
      }
    }
    return { size: count + QUIET * 2, path: d };
  }, [value]);
  return (
    <svg
      viewBox={`0 0 ${size} ${size}`}
      role="img"
      aria-label={label}
      shapeRendering="crispEdges"
      className="mx-auto aspect-square w-full max-w-64 rounded-xl"
    >
      <rect width={size} height={size} fill="#fff" />
      <path d={path} fill="#000" />
    </svg>
  );
}

/** The code to scan, its countdown, the copy button and what happens next. */
export function PairingQr({
  pairing,
  busy,
  onNewCode,
}: {
  pairing: PairingCode;
  busy: boolean;
  onNewCode: () => void;
}) {
  const t = useT();
  const [now, setNow] = useState(() => Date.now());
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, []);

  const left = secondsLeft(pairing.expires_at, now);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(pairing.pair_url);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };

  return (
    <div className="mt-3 space-y-4">
      {left > 0 ? (
        <>
          <QrCode value={pairing.pair_url} label={t("devicesPage.pair.qr_label")} />
          <p className="text-center text-sm text-muted-foreground">
            {t("devicesPage.pair.expires", { time: formatCountdown(left) })}
          </p>
          <div className="flex justify-center">
            <button type="button" className={outlineBtn} onClick={() => void copy()}>
              {copied ? <Check className="h-4 w-4" aria-hidden /> : <Copy className="h-4 w-4" aria-hidden />}
              <span aria-live="polite">{t(copied ? "devicesPage.pair.copied" : "devicesPage.pair.copy")}</span>
            </button>
          </div>
          <p className="text-xs text-muted-foreground">{t("devicesPage.pair.next")}</p>
        </>
      ) : (
        <div className="space-y-3 text-center" role="alert">
          <p className="text-sm">{t("devicesPage.pair.expired")}</p>
          <button type="button" className={solidBtn} onClick={onNewCode} disabled={busy}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden /> : <RefreshCw className="h-4 w-4" aria-hidden />}
            {t("devicesPage.pair.new_code")}
          </button>
        </div>
      )}
    </div>
  );
}

export function PairDialog({
  onClose,
  ...qr
}: {
  pairing: PairingCode;
  busy: boolean;
  onNewCode: () => void;
  onClose: () => void;
}) {
  const t = useT();
  return (
    <Dialog
      title={t("devicesPage.pair.title")}
      description={t("devicesPage.pair.description")}
      closeLabel={t("btn.close")}
      onClose={onClose}
    >
      <PairingQr {...qr} />
    </Dialog>
  );
}
