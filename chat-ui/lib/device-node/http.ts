/**
 * The HTTP calls a Node makes to the Gateway: pair, challenge, session, media
 * upload and the download of sound to play (ADL section 2), plus "talk to the agent" (`/v1/devices/talk`, a
 * question asked from the phone). These are the only endpoints the Node
 * ever invokes, and they carry no cookie and no chat token: the Node identity is
 * separate from the person's account.
 */

import { base64url, sha256Hex, signingHost, signingInput } from "./codec.ts";
import type { Manifest } from "./protocol.ts";
import type { Identity } from "./store.ts";
import type { TalkInfo, TalkQuestion, TalkTurn } from "./talk.ts";

export class GatewayError extends Error {
  readonly status: number;
  readonly code: string;
  /** From `Retry-After` on 429 / 503, when the Gateway sends it. */
  readonly retryAfterMs: number | undefined;
  constructor(status: number, code: string, message?: string, retryAfterMs?: number) {
    super(message ?? code);
    this.retryAfterMs = retryAfterMs;
    this.name = "GatewayError";
    this.status = status;
    this.code = code;
  }
}

export type FetchLike = (url: string, init: RequestInit) => Promise<Response>;

const LOOPBACK = new Set(["localhost", "127.0.0.1", "[::1]"]);

/** Normalises an API base and enforces TLS everywhere but loopback. */
export function checkApiBase(apiBase: string): string {
  const url = new URL(apiBase);
  if (url.protocol !== "https:" && !(url.protocol === "http:" && LOOPBACK.has(url.hostname))) {
    throw new GatewayError(0, "insecure_origin");
  }
  return url.href.replace(/\/$/, "");
}

async function call(fetchImpl: FetchLike, url: string, init: RequestInit): Promise<Record<string, unknown>> {
  let response: Response;
  try {
    // `redirect: "error"` keeps tickets, signatures and media on the paired origin.
    response = await fetchImpl(url, { ...init, cache: "no-store", credentials: "omit", redirect: "error" });
  } catch (error) {
    if ((error as Error)?.name === "AbortError") throw error;
    throw new GatewayError(0, "network_error");
  }
  const body = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  if (!response.ok) {
    const detail = (body.detail ?? {}) as { code?: string; message?: string };
    const retryAfter = Number(response.headers.get("Retry-After"));
    throw new GatewayError(
      response.status,
      detail.code ?? `http_${response.status}`,
      detail.message,
      retryAfter > 0 ? retryAfter * 1000 : undefined,
    );
  }
  return body;
}

function postJson(fetchImpl: FetchLike, url: string, body: unknown) {
  return call(fetchImpl, url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

/** Public JWK with only the members the Gateway accepts (never `d`). */
export type PublicJwk = { kty: "EC"; crv: "P-256"; x: string; y: string };

export async function pairNode(
  fetchImpl: FetchLike,
  apiBase: string,
  request: { code: string; publicKey: PublicJwk; nodeName: string; manifest: Manifest },
): Promise<{ nodeId: string; confirmationCode: string; apiBase: string }> {
  const base = checkApiBase(apiBase);
  const body = await postJson(fetchImpl, `${base}/v1/devices/pair`, request);
  // The Gateway's public base is the one it verifies signatures against. It must stay on
  // the origin we called, so that an answer can never bind this Node somewhere else.
  const paired = typeof body.apiBase === "string" && body.apiBase ? checkApiBase(body.apiBase) : base;
  if (new URL(paired).origin !== new URL(base).origin) throw new GatewayError(0, "origin_mismatch");
  return { nodeId: String(body.nodeId), confirmationCode: String(body.confirmationCode), apiBase: paired };
}

type Session = { ticket: string; expiresInSec: number };

/**
 * Sessions being opened. A Node has one challenge at a time, so two callers (the
 * connection and "talk", say) must share the request or one gets a bad signature.
 */
const opening = new WeakMap<Identity, Promise<Session>>();

/** Challenge → signature → ticket. Throws `pending_approval`, `revoked`, `unknown_node`. */
export function openSession(
  fetchImpl: FetchLike,
  identity: Identity,
  /** Called when the phone changed address, so that the change can be kept. */
  onMoved?: (identity: Identity) => unknown,
): Promise<Session> {
  let pending = opening.get(identity);
  if (!pending) {
    pending = signInAndMove(fetchImpl, identity, onMoved).finally(() => opening.delete(identity));
    opening.set(identity, pending);
  }
  return pending;
}

/** AION Node, at a fixed path of the paired origin: never an address a server writes. */
export const nodeBase = (apiBase: string): string => checkApiBase(new URL("/node", apiBase).href);

/**
 * AION answers `use_node` to a phone that connects directly while phones are set
 * to go through AION Node: the phone moves by itself, with the same key and
 * pairing. It goes back when the Node path says `use_direct` or no longer exists.
 */
async function signInAndMove(
  fetchImpl: FetchLike,
  identity: Identity,
  onMoved?: (identity: Identity) => unknown,
): Promise<Session> {
  try {
    return await signIn(fetchImpl, identity);
  } catch (error) {
    const code = error instanceof GatewayError ? error.code : "";
    if (code === "use_node" && !identity.directBase) {
      identity.directBase = identity.apiBase;
      identity.apiBase = nodeBase(identity.apiBase);
    } else if ((code === "use_direct" || code === "http_404") && identity.directBase) {
      identity.apiBase = identity.directBase;
      delete identity.directBase;
    } else {
      throw error;
    }
    await onMoved?.(identity);
    return signIn(fetchImpl, identity);
  }
}

async function signIn(fetchImpl: FetchLike, identity: Identity): Promise<Session> {
  const challenge = await postJson(fetchImpl, `${identity.apiBase}/v1/devices/session/challenge`, {
    nodeId: identity.nodeId,
  });
  const nonce = String(challenge.nonce);
  // WebCrypto already returns the raw r||s form ADL asks for.
  const signature = await crypto.subtle.sign(
    { name: "ECDSA", hash: "SHA-256" },
    identity.privateKey,
    signingInput(identity.nodeId, signingHost(identity.apiBase), nonce),
  );
  const session = await postJson(fetchImpl, `${identity.apiBase}/v1/devices/session`, {
    nodeId: identity.nodeId,
    nonce,
    signature: base64url(new Uint8Array(signature)),
  });
  return { ticket: String(session.ticket), expiresInSec: Number(session.expiresInSec) || 600 };
}

export async function uploadMedia(
  fetchImpl: FetchLike,
  apiBase: string,
  ticket: string,
  target: string,
  blob: Blob,
  signal?: AbortSignal,
  // Only for a question the person spoke to an agent; never for the result of a call (ADL 2.5).
  purpose?: "talk",
): Promise<{ mediaId: string }> {
  const bytes = await blob.arrayBuffer();
  const body = await call(fetchImpl, `${apiBase}/v1/devices/media`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${ticket}`,
      "Content-Type": blob.type,
      "X-ADL-SHA256": await sha256Hex(bytes),
      "X-ADL-Target": target,
      ...(purpose ? { "X-ADL-Purpose": purpose } : {}),
    },
    body: bytes,
    signal,
  });
  return { mediaId: String(body.mediaId) };
}

const SOUND_TYPES = ["audio/wav", "audio/mpeg"];
const MAX_SOUND_BYTES = 10 * 1024 * 1024;
/** Only this path, under the paired API base: never an address the server writes in full. */
const SOUND_PATH = /^\/v1\/devices\/media\/(?!\.\.?$)[A-Za-z0-9_.~-]+$/;

export const isSoundPath = (mediaPath: unknown): mediaPath is string =>
  typeof mediaPath === "string" && SOUND_PATH.test(mediaPath);

/** Downloads a sound the server made for this Node. It stays in memory only. */
export async function fetchSound(
  fetchImpl: FetchLike,
  apiBase: string,
  ticket: string,
  mediaPath: string,
  signal: AbortSignal,
): Promise<Blob> {
  if (!isSoundPath(mediaPath)) throw new GatewayError(0, "invalid_media_path");
  let response: Response;
  try {
    response = await fetchImpl(`${apiBase}${mediaPath}`, {
      method: "GET",
      headers: { Authorization: `Bearer ${ticket}` },
      cache: "no-store",
      credentials: "omit",
      redirect: "error",
      signal,
    });
  } catch (error) {
    signal.throwIfAborted();
    throw new GatewayError(0, (error as Error)?.name === "AbortError" ? "aborted" : "network_error");
  }
  if (!response.ok) {
    const body = (await response.json().catch(() => ({}))) as { detail?: { code?: string } };
    throw new GatewayError(response.status, body.detail?.code ?? `http_${response.status}`);
  }
  const sound = await response.blob();
  const type = sound.type.split(";")[0].trim().toLowerCase();
  if (!SOUND_TYPES.includes(type) || sound.size > MAX_SOUND_BYTES) throw new GatewayError(0, "unsupported_sound");
  return sound;
}

/** "Talk to the agent" calls, authenticated with the same ticket as the media upload. */
export function talkRequests(fetchImpl: FetchLike, apiBase: string, ticket: string) {
  const auth = { Authorization: `Bearer ${ticket}` };
  const url = (path = "") => `${apiBase}/v1/devices/talk${path}`;
  return {
    info: async (): Promise<TalkInfo> => {
      const body = await call(fetchImpl, url(), { method: "GET", headers: auth });
      return {
        available: body.available === true,
        reason: typeof body.reason === "string" ? body.reason : undefined,
        agents: (Array.isArray(body.agents) ? (body.agents as TalkInfo["agents"]) : []).map((a) => ({
          slug: a.slug,
          name: a.name,
          transcription: a.transcription === "device" ? ("device" as const) : ("server" as const),
          available: a.available !== false,
          reason: typeof a.reason === "string" ? a.reason : undefined,
        })),
      };
    },
    start: async (turn: TalkQuestion) => {
      const body = await call(fetchImpl, url(), {
        method: "POST",
        headers: { ...auth, "Content-Type": "application/json" },
        body: JSON.stringify(turn),
      });
      return { turnId: String(body.turnId), conversationId: String(body.conversationId) };
    },
    turn: async (turnId: string) =>
      (await call(fetchImpl, url(`/${encodeURIComponent(turnId)}`), { method: "GET", headers: auth })) as TalkTurn,
    stop: async (turnId: string) => {
      await call(fetchImpl, url(`/${encodeURIComponent(turnId)}/stop`), { method: "POST", headers: auth });
    },
  };
}

/** Non-extractable P-256 key pair; only the public half can be exported. */
export async function generateNodeKey(): Promise<{ privateKey: CryptoKey; publicJwk: PublicJwk }> {
  const pair = await crypto.subtle.generateKey({ name: "ECDSA", namedCurve: "P-256" }, false, ["sign", "verify"]);
  const jwk = await crypto.subtle.exportKey("jwk", pair.publicKey);
  return { privateKey: pair.privateKey, publicJwk: { kty: "EC", crv: "P-256", x: jwk.x!, y: jwk.y! } };
}
