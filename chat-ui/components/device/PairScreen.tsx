"use client";

/**
 * /devices/pair: opened by scanning the QR code. Takes the single-use code from
 * the URL fragment (and removes it from the address bar at once), lets the
 * person choose what the phone may offer (preselected from the link's `want`), then shows the confirmation number until
 * somebody types it in AION and approves the device.
 */

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Loader2 } from "lucide-react";

import { AuthAlert, AuthHeading, AuthShell, authInputCls, authPrimaryBtnCls } from "@/components/auth/AuthShell";
import { ConfirmationCode } from "@/components/device/ConfirmationCode";
import { DeviceToggles } from "@/components/device/DeviceToggles";
import { absoluteApiBase } from "@/lib/config";
import { cn } from "@/lib/cn";
import { usePhoneNode } from "@/lib/device-node/react";
import { GatewayError } from "@/lib/device-node/http";
import { wantedChildren } from "@/lib/device-node/want";
import { useT } from "@/lib/i18n/use-t";

type Step = "form" | "sending" | "waiting" | "rejected";

export function PairScreen() {
  const t = useT();
  const router = useRouter();
  const { node, state, support } = usePhoneNode();
  const codeRef = useRef<string | null>(null);
  const [hasCode, setHasCode] = useState<boolean | null>(null);
  const [name, setName] = useState<string | null>(null);
  const [step, setStep] = useState<Step>("form");
  const [error, setError] = useState<string | null>(null);
  /** What the link asks for, until the node is loaded and takes it. */
  const [want, setWant] = useState<string | null>(null);

  useEffect(() => {
    // The ref survives StrictMode's second effect run, after the fragment is already gone.
    const read = () => {
      const fragment = new URLSearchParams(window.location.hash.slice(1));
      const code = fragment.get("code")?.trim();
      if (window.location.hash) {
        window.history.replaceState(null, "", window.location.pathname + window.location.search);
      }
      if (code) {
        codeRef.current = code;
        setWant(fragment.get("want"));
        setStep("form");
        setError(null);
      }
      setHasCode(!!codeRef.current);
    };
    read();
    window.addEventListener("hashchange", read);
    return () => window.removeEventListener("hashchange", read);
  }, []);

  const loaded = !!state && state.phase !== "loading";
  useEffect(() => {
    // Only a hint: it moves switches the person still sees and can change.
    if (node && loaded && want) node.preselect(wantedChildren(want));
  }, [node, loaded, want]);

  useEffect(() => {
    if (step !== "waiting" || !node) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const check = async () => {
      const result = await node.checkApproval();
      if (cancelled) return;
      if (result === "approved") router.replace("/device");
      else if (result === "revoked") setStep("rejected");
      else timer = setTimeout(check, 3000);
    };
    void check();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [step, node, router]);

  const deviceName = name ?? t("device.pair.name_default");

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    if (!node || !codeRef.current) return;
    setError(null);
    setStep("sending");
    node.unlockSpeech();
    const refused = await node.requestAccess();
    if (refused) {
      setError(t("device.permission_error", { device: t(`device.child.${refused}`) }));
      setStep("form");
      return;
    }
    try {
      await node.pair(codeRef.current, deviceName.trim() || t("device.pair.name_default"), absoluteApiBase());
      codeRef.current = null;
      setStep("waiting");
    } catch (cause) {
      const code = cause instanceof GatewayError ? cause.code : "";
      const status = cause instanceof GatewayError ? cause.status : 0;
      const key =
        code === "invalid_pairing_code" ? "invalid" : code === "devices_disabled" ? "disabled" : status === 429 ? "rate" : "failed";
      setError(t(`device.pair.${key}`));
      setStep("form");
    }
  }

  if (support === "insecure" || support === "unsupported") {
    return (
      <AuthShell>
        <AuthHeading title={t("device.pair.heading")} />
        <AuthAlert>{t(`device.${support}`)}</AuthAlert>
      </AuthShell>
    );
  }

  if (!node || !state || state.phase === "loading" || hasCode === null) {
    return (
      <AuthShell>
        <AuthHeading title={t("device.pair.heading")} srOnly />
        <div className="flex justify-center py-6">
          <Loader2 className="h-5 w-5 animate-spin text-primary" aria-hidden />
        </div>
      </AuthShell>
    );
  }

  if (step === "waiting" || step === "rejected") {
    return (
      <AuthShell>
        <AuthHeading title={t("device.pair.heading")} />
        {step === "waiting" ? (
          <ConfirmationCode code={state.confirmationCode} />
        ) : (
          <AuthAlert>{t("device.confirm.rejected")}</AuthAlert>
        )}
      </AuthShell>
    );
  }

  return (
    <AuthShell>
      <AuthHeading title={t("device.pair.heading")} description={t("device.pair.intro")} />
      {!hasCode ? (
        <AuthAlert>{t("device.pair.no_code")}</AuthAlert>
      ) : (
        <form onSubmit={submit} className="flex flex-col gap-4">
          {state.phase === "paired" && <AuthAlert>{t("device.pair.replaces")}</AuthAlert>}
          <label className="flex flex-col gap-1.5 text-sm font-medium">
            {t("device.pair.name")}
            <input
              className={cn(authInputCls, "min-h-12")}
              value={deviceName}
              maxLength={120}
              onChange={(e) => setName(e.target.value)}
            />
          </label>
          <DeviceToggles node={node} state={state} />
          {error && <AuthAlert>{error}</AuthAlert>}
          <button type="submit" className={cn(authPrimaryBtnCls, "h-auto min-h-12 py-2")} disabled={step === "sending"}>
            {step === "sending" && <Loader2 className="h-4 w-4 animate-spin" aria-hidden />}
            {t("device.pair.submit")}
          </button>
        </form>
      )}
    </AuthShell>
  );
}
