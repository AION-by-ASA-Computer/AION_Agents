/**
 * The running phone Node: children and their states, the tools, the two modes,
 * consent prompts, the privacy pause and event emission. Framework-free; the
 * React pages only read `getState()` and call the public methods.
 *
 * Rule that shapes this file: the Node never looks active while it is blind, and
 * the privacy pause always wins over whatever the Gateway asked.
 */

import { bounded } from "./bounded.ts";
import { RecognitionError } from "./recognition.ts";
import { runBurst } from "./burst.ts";
import { backoffMs, NodeConnection, type LinkStatus } from "./connection.ts";
import { EventHub } from "./events.ts";
import {
  FRAMES_CAPABILITY,
  FRAMES_CLOSED,
  jpegFrame,
  MAX_FPS,
  MAX_FRAME_WIDTH,
  MAX_JPEG_FRAME_BYTES,
  STILL_FPS,
  type FramesRequest,
} from "./frames.ts";
import {
  fetchSound,
  GatewayError,
  generateNodeKey,
  isSoundPath,
  openSession,
  pairNode,
  talkRequests,
  uploadMedia,
  type FetchLike,
} from "./http.ts";
import type { CameraHandle, Detector, DetectorFactory, Facing, MediaBackend } from "./media.ts";
import {
  AdlError,
  ADL_VERSION,
  CHILD_IDS,
  type CameraId,
  type ChildId,
  type ChildState,
  type EventMedia,
  type Manifest,
  type ManifestChild,
} from "./protocol.ts";
import { InvalidArguments, NodeServer, type DeviceHost, type ToolContext, type ToolOutput } from "./server.ts";
import { DEFAULT_SETTINGS, type Identity, type NodeStore, type Settings } from "./store.ts";
import type { TalkHost } from "./talk.ts";

const CONSENT_TIMEOUT_MS = 30_000;
/** A photo takes a fraction of a second: its banner stays at least this long. */
const PHOTO_NOTICE_MS = 2_500;
const DISPLAY_TIMEOUT_SEC = 60;
const SNAPSHOT_MAX_WIDTH = 1920;
const EVENT_SNAPSHOT_WIDTH = 1280;
const CAMERA_RETRY_MS = 5_000;
/** What `camera.burst` offers; larger requests are cut to it. */
const BURST_LIMITS = { maxSeconds: 15, maxCount: 16, maxWidth: 1280 };
const BURST_WIDTH = 768;
/** Longest wait for the browser to open a camera or hand over a picture. */
const CAMERA_TIMEOUT_MS = 15_000;
/** Time a recording may take on top of its length (access dialog, encoding). */
const RECORD_GRACE_MS = 30_000;
/** Backstop for one sound or sentence, waiting for the one before it included. */
const SOUND_TIMEOUT_MS = 10 * 60_000;
/** Longest recognised text of a call or a question (ADL 5). */
const MAX_TRANSCRIPT = 4_000;
/** Longest question the Gateway accepts. */
const TALK_MAX_SEC = 60;
/** Capability each part needs when somebody asks the phone to offer it. */
const ASKS_PERMISSION: readonly ChildId[] = ["camera-back", "camera-front", "mic"];
/** A longer `Retry-After` than this fails the capture instead of holding it. */
const MAX_UPLOAD_WAIT_MS = 10_000;
/** Link states in which nothing the camera sees could ever be delivered. */
const UNUSABLE: ReadonlySet<LinkStatus> = new Set(["pending_approval", "replaced", "revoked", "unknown_node"]);

export type Prompt =
  | { id: number; kind: "consent"; action: "camera.snapshot" | "camera.burst" | "mic.record" | "mic.transcribe"; target: ChildId; seconds?: number }
  | { id: number; kind: "display"; text: string; options: string[] };

export type Capture = {
  target: ChildId;
  kind: "photo" | "audio" | "watch";
  endsAt?: number;
  /** Watching only: its length, and the camera's stream to show while it lasts. */
  seconds?: number;
  preview?: unknown;
};

export type NodeState = {
  phase: "loading" | "unpaired" | "paired";
  nodeName: string;
  confirmationCode: string;
  link: LinkStatus;
  settings: Settings;
  supported: Record<ChildId, boolean>;
  children: { id: ChildId; state: ChildState; denied: boolean }[];
  /** The person tapped Start: the Node may connect and, in station mode, watch. */
  started: boolean;
  prompt: Prompt | null;
  capture: Capture | null;
  /** A picture was just taken or is being taken. */
  photoNotice: boolean;
  /** Stream of the station camera, for the live preview. */
  preview: unknown;
  motion: boolean;
  /** Pictures going to AION Node: being sent, or stopped by the person. */
  video: "off" | "sending" | "stopped";
};

export type NodeDependencies = {
  store: NodeStore;
  media: MediaBackend;
  detectorFactory: DetectorFactory;
  fetchImpl: FetchLike;
  WebSocketImpl?: typeof WebSocket;
  software: { name: string; version: string };
  platform: string;
  /** Extra readings for `device.status`. */
  readStatus?: () => Promise<{ battery?: number; network?: string }>;
};

type ChildInfo = Pick<ManifestChild, "class" | "label" | "indicator" | "facing">;

const CHILD_INFO: Record<ChildId, ChildInfo> = {
  "camera-back": { class: "camera", label: "Back camera", indicator: "screen", facing: "back" },
  "camera-front": { class: "camera", label: "Front camera", indicator: "screen", facing: "front" },
  mic: { class: "microphone", label: "Microphone", indicator: "screen" },
  speaker: { class: "speaker", label: "Speaker", indicator: "none" },
  display: { class: "display", label: "Screen", indicator: "none" },
};

const CAPABILITIES: Record<ChildId, Record<string, Record<string, unknown>>> = {
  "camera-back": { "camera.snapshot": { maxWidth: SNAPSHOT_MAX_WIDTH }, "camera.burst": BURST_LIMITS },
  "camera-front": { "camera.snapshot": { maxWidth: SNAPSHOT_MAX_WIDTH }, "camera.burst": BURST_LIMITS },
  mic: { "mic.record": { maxSeconds: 60 } },
  speaker: { "speaker.say": {}, "speaker.play": { formats: ["audio/wav", "audio/mpeg"] } },
  display: { "display.show": { maxOptions: 4 } },
};

const facingOf = (camera: CameraId): Facing => (camera === "camera-back" ? "environment" : "user");
const isCamera = (id: ChildId): id is CameraId => id === "camera-back" || id === "camera-front";

export class PhoneNode implements DeviceHost {
  private deps: NodeDependencies;
  private identity: Identity | null = null;
  private hub: EventHub;
  private server: NodeServer;
  private connection: NodeConnection | null = null;
  private listeners = new Set<() => void>();
  private state: NodeState;

  private visible = true;
  private denied = new Set<ChildId>();
  private lost = new Set<ChildId>();
  private camera: CameraHandle | null = null;
  /** The station camera being opened, so that nothing else opens one meanwhile. */
  private opening: Promise<void> | null = null;
  /** While above zero somebody else is using a camera: the station waits. */
  private holds = 0;
  private cameraRetry: ReturnType<typeof setTimeout> | null = null;
  private detector: Detector | null = null;
  /** The pictures AION Node is receiving now. */
  private stream: (FramesRequest & { id: number; openedAt: number; sequence: number }) | null = null;
  private pictureTimer: ReturnType<typeof setTimeout> | null = null;
  private lastStreamId = 0;
  /** Aborted by pause and by leaving the foreground; reason is the `AdlError` to report. */
  private operations = new Set<AbortController>();
  private settle: ((answer: { choice?: string; accepted: boolean }) => void) | null = null;
  private promptCounter = 0;
  private photoTimer: ReturnType<typeof setTimeout> | undefined;
  /** End of the last sound or sentence asked for: they are heard one at a time, in order. */
  private sound: Promise<unknown> = Promise.resolve();
  /** What the agent is saying through a tool call; a spoken question silences it. */
  private voices = new Set<AbortController>();
  /** The observation going on: `stop` ends it and keeps what was seen. */
  private burst: { signal: AbortSignal; stop: AbortController } | null = null;
  private manifestFingerprint = "";
  private emitting: Promise<void> = Promise.resolve();

  constructor(deps: NodeDependencies) {
    this.deps = deps;
    this.hub = new EventHub(deps.store);
    this.server = new NodeServer(this, this.hub);
    this.state = {
      phase: "loading",
      nodeName: "",
      confirmationCode: "",
      link: "stopped",
      settings: DEFAULT_SETTINGS,
      supported: this.supported(),
      children: [],
      started: false,
      prompt: null,
      capture: null,
      photoNotice: false,
      preview: null,
      motion: false,
      video: "off",
    };
  }

  // --- state ---------------------------------------------------------------

  getState = (): NodeState => this.state;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => void this.listeners.delete(listener);
  };

  private update(patch: Partial<NodeState>) {
    this.state = { ...this.state, ...patch };
    this.listeners.forEach((listener) => listener());
  }

  private supported(): Record<ChildId, boolean> {
    const { camera, microphone, speaker } = this.deps.media.support();
    return { "camera-back": camera, "camera-front": camera, mic: microphone, speaker, display: true };
  }

  /** Children the browser supports and the person switched on. */
  private declared(): ChildId[] {
    const supported = this.supported();
    return CHILD_IDS.filter((id) => supported[id] && this.state.settings.enabled[id]);
  }

  /**
   * Whether the person holding the phone allows captures by this part without a
   * question: station mode, its switch on, and they have been told so. Sent to
   * the Gateway, and required here as well before a prompt is ever skipped.
   */
  private unattended(id: ChildId): boolean {
    const { mode, paused, stationNotice, unattendedCamera, unattendedMic } = this.state.settings;
    if (mode !== "station" || paused || !stationNotice) return false;
    if (isCamera(id)) return unattendedCamera !== false;
    return id === "mic" && unattendedMic === true;
  }

  private childState(id: ChildId): ChildState {
    // In station mode the other camera stays available: the station pauses for it.
    if (this.state.settings.paused || !this.visible) return "offline";
    if (this.denied.has(id) || this.lost.has(id)) return "error";
    return "online";
  }

  getManifest(): Manifest {
    return {
      adlVersion: ADL_VERSION,
      revision: this.state.settings.revision,
      class: "phone",
      platform: this.deps.platform,
      software: this.deps.software,
      limits: { maxConcurrentCalls: 2 },
      children: this.declared().map((id) => ({
        id,
        ...CHILD_INFO[id],
        bus: "builtin",
        stableId: "builtin",
        state: this.childState(id),
        ...(this.unattended(id) ? { unattended: true as const } : {}),
        capabilities: {
          ...this.capabilities(id),
          "device.status": {},
          // Offered only while pictures may flow: AION Node asks for no others.
          ...(this.maySend(id) ? { [FRAMES_CAPABILITY]: { maxWidth: MAX_FRAME_WIDTH, maxFps: MAX_FPS } } : {}),
        },
        // What the camera can report, whatever the mode: the owner grants events in
        // advance and keeps them across mode changes. They are only ever sent while
        // Station mode watches with this camera.
        // Motion only: what needs a model is added by AION Node on the way through.
        events: isCamera(id) ? ["vision.motion"] : [],
      })),
    };
  }

  private capabilities(id: ChildId): Record<string, Record<string, unknown>> {
    // Declared only once it has been seen to work. Where the sound goes is not knowable here.
    if (id === "mic" && this.state.settings.recognition && this.deps.media.listen) {
      return { ...CAPABILITIES.mic, "mic.transcribe": { processing: "unknown" } };
    }
    if (id !== "speaker" || this.deps.media.support().playback) return CAPABILITIES[id];
    return { "speaker.say": CAPABILITIES.speaker["speaker.say"] };
  }

  /**
   * Starts the browser's recognition and drops it as soon as it listens, to know
   * whether it works here. Must run from a tap; asked once, then remembered.
   */
  private async probeRecognition(): Promise<void> {
    const { recognition, paused, enabled } = this.state.settings;
    if (!this.deps.media.listen || recognition !== undefined || paused || !enabled.mic || this.state.capture) return;
    const probe = new AbortController();
    try {
      await this.deps.media.listen({ seconds: 8, signal: probe.signal, onStart: () => probe.abort() });
      return;
    } catch (error) {
      // Aborted by `onStart`: it works. A refusal is remembered as "not tried".
      if (!probe.signal.aborted) {
        if (!(error instanceof RecognitionError) || error.reason !== "unavailable") return;
      }
    }
    this.saveSettings({ recognition: probe.signal.aborted });
    this.changed();
  }

  /** Recomputes the children and tells the Gateway if the manifest changed. */
  private changed() {
    // Said before the capability goes, so that AION Node stops asking at once.
    if (this.stream && !this.maySend(this.stream.target as ChildId)) this.stopStream(true);
    this.refreshVideo();
    this.update({
      supported: this.supported(),
      children: this.declared().map((id) => ({ id, state: this.childState(id), denied: this.denied.has(id) })),
    });
    const fingerprint = JSON.stringify(this.getManifest().children);
    if (fingerprint === this.manifestFingerprint) return;
    const first = this.manifestFingerprint === "";
    this.manifestFingerprint = fingerprint;
    if (first) return;
    const revision = this.state.settings.revision + 1;
    this.saveSettings({ revision });
    this.connection?.send({
      jsonrpc: "2.0",
      method: "notifications/com.aion-asa/device_changed",
      params: { revision },
    });
  }

  private saveSettings(patch: Partial<Settings>) {
    const settings = { ...this.state.settings, ...patch };
    this.update({ settings });
    void this.deps.store.setSettings(settings);
  }

  // --- lifecycle -------------------------------------------------------------

  async load(): Promise<void> {
    const [identity, settings] = await Promise.all([this.deps.store.getIdentity(), this.deps.store.getSettings()]);
    this.identity = identity;
    this.update({
      settings,
      phase: identity ? "paired" : "unpaired",
      nodeName: identity?.nodeName ?? "",
      confirmationCode: identity?.confirmationCode ?? "",
    });
    await this.checkPermissions();
    this.changed();
  }

  private async checkPermissions() {
    const camera = await this.deps.media.permissionState("camera");
    const microphone = await this.deps.media.permissionState("microphone");
    const set = (id: ChildId, isDenied: boolean) => (isDenied ? this.denied.add(id) : this.denied.delete(id));
    // "prompt" or "unknown" leaves an earlier refusal in place until access works again.
    if (camera === "denied" || camera === "granted") {
      set("camera-back", camera === "denied");
      set("camera-front", camera === "denied");
    }
    if (microphone === "denied" || microphone === "granted") set("mic", microphone === "denied");
  }

  /** Switches a child on or off; switching a camera or microphone on asks the browser first. */
  async setEnabled(id: ChildId, enabled: boolean): Promise<void> {
    // Switching the microphone on again is how the person asks to try recognition again.
    if (id === "mic" && enabled && this.state.settings.recognition === false) this.saveSettings({ recognition: undefined });
    if (enabled && (isCamera(id) || id === "mic")) {
      try {
        const ask = () =>
          this.deps.media.requestPermission(
            id === "mic" ? "microphone" : "camera",
            isCamera(id) ? facingOf(id) : undefined,
          );
        // Asking for a camera opens it, which would cut the station's picture (iOS).
        await (isCamera(id) ? this.withStationPaused(ask) : ask());
        this.denied.delete(id);
      } catch (error) {
        this.denied.add(id);
        this.changed();
        throw error;
      }
    }
    this.saveSettings({ enabled: { ...this.state.settings.enabled, [id]: enabled } });
    this.changed();
    if (id === "mic" && enabled) await this.probeRecognition();
    await this.syncStation();
  }

  /**
   * Switches on what the pairing link suggests, without asking the browser yet:
   * the permission prompts come with the tap on "Pair" (`requestAccess`).
   */
  preselect(ids: ChildId[]): void {
    if (!ids.length) return;
    const enabled = { ...this.state.settings.enabled };
    for (const id of ids) enabled[id] = true;
    this.saveSettings({ enabled });
    this.changed();
  }

  /** Asks the browser for every camera and microphone switched on; returns a refused one. */
  async requestAccess(): Promise<ChildId | null> {
    for (const id of this.declared().filter((child) => ASKS_PERMISSION.includes(child))) {
      try {
        await this.setEnabled(id, true);
      } catch {
        return id;
      }
    }
    return null;
  }

  /** Pairs with the code of the QR link. Returns the number the approver must type. */
  async pair(code: string, nodeName: string, apiBase: string): Promise<string> {
    const { privateKey, publicJwk } = await generateNodeKey();
    const result = await pairNode(this.deps.fetchImpl, apiBase, {
      code,
      publicKey: publicJwk,
      nodeName,
      manifest: this.getManifest(),
    });
    this.stopLive();
    // Events buffered for an earlier pairing belong to another Node.
    await this.deps.store.dropEventsThrough(Number.MAX_SAFE_INTEGER);
    this.talkTicket = null;
    this.identity = {
      privateKey,
      nodeId: result.nodeId,
      apiBase: result.apiBase,
      nodeName,
      confirmationCode: result.confirmationCode,
    };
    await this.deps.store.setIdentity(this.identity);
    this.update({
      phase: "paired",
      nodeName,
      confirmationCode: result.confirmationCode,
      link: "pending_approval",
      started: false,
    });
    return result.confirmationCode;
  }

  /** Used by the pairing page while it waits for somebody to approve the phone. */
  async checkApproval(): Promise<"approved" | "pending" | "revoked" | "unreachable"> {
    if (!this.identity) return "revoked";
    try {
      await openSession(this.deps.fetchImpl, this.identity, this.moved);
      return "approved";
    } catch (error) {
      const code = error instanceof GatewayError ? error.code : "";
      if (code === "pending_approval") return "pending";
      return code === "revoked" || code === "unknown_node" ? "revoked" : "unreachable";
    }
  }

  /** Forgets the key and the pairing on this phone. */
  async unpair(): Promise<void> {
    this.stopLive();
    this.identity = null;
    this.talkTicket = null;
    await this.deps.store.clear();
    this.update({
      phase: "unpaired",
      settings: DEFAULT_SETTINGS,
      nodeName: "",
      confirmationCode: "",
      link: "stopped",
    });
    this.manifestFingerprint = "";
    this.changed();
  }

  /** Lets the phone speak later: call it from a tap (Safari's rule). */
  unlockSpeech(): void {
    this.deps.media.unlockSpeech();
  }

  /** Keeps the new address of a phone that moved to or from AION Node. */
  private moved = async (identity: Identity) => {
    await this.deps.store.setIdentity(identity);
    this.changed();
  };

  /** Goes live. Must be called from a tap (speech unlock, wake lock). */
  async start(): Promise<void> {
    if (!this.identity || this.state.started) return;
    this.deps.media.unlockSpeech();
    // Still inside the tap: phones paired before may not have been asked yet.
    void this.probeRecognition();
    this.update({ started: true });
    this.connection = new NodeConnection({
      identity: this.identity,
      fetchImpl: this.deps.fetchImpl,
      WebSocketImpl: this.deps.WebSocketImpl,
      server: this.server,
      onMoved: this.moved,
      onStatus: (link) => this.linkChanged(link),
    });
    this.connection.start();
    await this.syncStation();
  }

  /**
   * A Node that is revoked, replaced or not yet approved serves nobody, so it
   * must not keep watching. A short network drop does not count: events are buffered.
   */
  private linkChanged(link: LinkStatus) {
    this.update({ link });
    if (UNUSABLE.has(link)) {
      this.abortOperations(new AdlError("offline"));
      this.stopStation();
    } else if (link === "online") {
      void this.syncStation();
    }
  }

  stopLive(): void {
    this.closeFrames();
    this.abortOperations(new AdlError("offline"));
    this.update({ started: false });
    this.stopStation();
    this.connection?.stop();
    this.connection = null;
  }

  /** "Reconnect" after another tab or device took the connection over. */
  restartConnection(): void {
    this.connection?.stop();
    this.connection?.start();
  }

  /** The network came back. */
  online(): void {
    this.connection?.reconnect();
  }

  // --- modes, pause, foreground ----------------------------------------------

  async setMode(mode: Settings["mode"]): Promise<void> {
    // Choosing Station shows what it allows, with its switches, right below.
    this.saveSettings({ mode, ...(mode === "station" ? { stationNotice: true, videoStopped: false } : {}) });
    this.changed();
    await this.syncStation();
  }

  /**
   * The person tapped Start under the notice that station mode does not ask:
   * phones that were already stations before get the switches only from here.
   */
  acknowledgeStation(): void {
    if (this.state.settings.mode !== "station" || this.state.settings.stationNotice) return;
    this.saveSettings({ stationNotice: true });
    this.changed();
  }

  // --- pictures for AION Node ------------------------------------------------

  /**
   * Whether pictures of this camera may go to AION Node: on its path only (a
   * direct connection never gets the video), station mode watching with this
   * camera, in front, not paused and not stopped by the person.
   */
  private maySend(id: ChildId): boolean {
    const { paused, mode, stationCamera, enabled, videoStopped } = this.state.settings;
    return (
      !!this.identity?.directBase && this.visible && !paused && !videoStopped && mode === "station" && id === stationCamera && !!enabled[id]
    );
  }

  openFrames(request: FramesRequest): number {
    if (!this.identity?.directBase) throw new AdlError("permission_denied", "pictures are only for AION Node");
    const target = request.target as ChildId;
    if (!CHILD_IDS.includes(target) || !isCamera(target)) throw new AdlError("unknown_target");
    if (this.state.settings.paused) throw new AdlError("privacy_mode");
    if (!this.visible) throw new AdlError("not_in_foreground");
    if (this.state.settings.videoStopped) throw new AdlError("user_declined");
    if (!this.maySend(target)) throw new AdlError("capability_busy");
    this.stopStream(false);
    const stream = { ...request, id: ++this.lastStreamId, openedAt: Date.now(), sequence: 0 };
    this.stream = stream;
    this.refreshVideo();
    // The first picture follows the answer that names the stream.
    this.pictureTimer = setTimeout(() => void this.sendPicture(stream), 0);
    return stream.id;
  }

  closeFrames(streamId?: number): void {
    if (streamId !== undefined && this.stream?.id !== streamId) return;
    this.stopStream(false);
  }

  /** `announce`: the phone stopped by itself and AION Node has to know. */
  private stopStream(announce: boolean): void {
    if (this.pictureTimer) clearTimeout(this.pictureTimer);
    this.pictureTimer = null;
    if (!this.stream) return;
    if (announce) this.connection?.send({ jsonrpc: "2.0", method: FRAMES_CLOSED, params: { streamId: this.stream.id } });
    this.stream = null;
    this.refreshVideo();
  }

  async mediaTicket(): Promise<string> {
    if (!this.identity?.directBase || !this.connection) throw new AdlError("permission_denied");
    return this.connection.getTicket();
  }

  /** The person's Stop (and resume) of the video. */
  setVideoStopped(videoStopped: boolean): void {
    this.saveSettings({ videoStopped });
    this.changed();
  }

  private refreshVideo(): void {
    const { videoStopped, mode, paused } = this.state.settings;
    // "Stopped" offers the way back, so it shows only where resuming would send again.
    const stopped = videoStopped && mode === "station" && !paused && !!this.identity?.directBase;
    const video = this.stream ? "sending" : stopped ? "stopped" : "off";
    if (video !== this.state.video) this.update({ video });
  }

  /** One picture, then the next one later: never two at once, so nothing queues. */
  private async sendPicture(stream: NonNullable<PhoneNode["stream"]>): Promise<void> {
    const startedAt = Date.now();
    const camera = this.camera;
    if (camera && this.state.settings.stationCamera === stream.target) {
      try {
        const { blob } = await camera.still(stream.maxWidth);
        const jpeg = new Uint8Array(await blob.arrayBuffer());
        // Pause, Stop or a mode change may have come while the picture was taken.
        if (this.stream === stream && jpeg.length + 16 <= MAX_JPEG_FRAME_BYTES) {
          this.connection?.sendPicture(jpegFrame(jpeg, stream.id, stream.sequence++, Date.now() - stream.openedAt));
        }
      } catch {
        // The camera is changing hands: the next one will do.
      }
    }
    if (this.stream !== stream) return;
    const fps = this.state.motion ? stream.fps : STILL_FPS;
    this.pictureTimer = setTimeout(() => void this.sendPicture(stream), Math.max(0, 1000 / fps - (Date.now() - startedAt)));
  }

  setUnattended(part: "camera" | "mic", on: boolean): void {
    this.saveSettings({ stationNotice: true, ...(part === "camera" ? { unattendedCamera: on } : { unattendedMic: on }) });
    this.changed();
  }

  async setStationCamera(stationCamera: CameraId): Promise<void> {
    this.stopStation();
    this.saveSettings({ stationCamera });
    this.changed();
    await this.syncStation();
  }

  /** The privacy pause: stops everything now, then reports it. */
  async setPaused(paused: boolean): Promise<void> {
    if (paused) this.abortOperations(new AdlError("privacy_mode"));
    this.saveSettings({ paused });
    if (paused) this.stopStation();
    this.changed();
    if (!paused) await this.syncStation();
  }

  async setVisible(visible: boolean): Promise<void> {
    if (visible === this.visible) return;
    this.visible = visible;
    if (!visible) {
      this.abortOperations(new AdlError("not_in_foreground"));
      this.stopStation();
      this.changed();
      return;
    }
    await this.checkPermissions();
    this.changed();
    await this.syncStation();
  }

  private abortOperations(reason: AdlError) {
    for (const controller of this.operations) {
      // Leaving the page ends an observation with what it has, instead of failing it.
      if (reason.adlCode === "not_in_foreground" && controller.signal === this.burst?.signal) this.burst.stop.abort(reason);
      else controller.abort(reason);
    }
    this.settle?.({ accepted: false });
  }

  private watching(): boolean {
    const { paused, mode, stationCamera, enabled } = this.state.settings;
    return this.state.started && !UNUSABLE.has(this.state.link) && this.visible && !paused && mode === "station" && !!enabled[stationCamera];
  }

  /** Opens or closes the station camera and detector to match the current settings. */
  private async syncStation(): Promise<void> {
    if (!this.watching()) return this.stopStation();
    if (this.camera || this.opening || this.holds) return;
    const target = this.state.settings.stationCamera;
    this.opening = this.openStation(target);
    try {
      await this.opening;
    } finally {
      this.opening = null;
    }
    // The wanted camera changed while this one was opening.
    if (!this.camera && this.watching() && this.state.settings.stationCamera !== target) await this.syncStation();
  }

  private async openStation(target: CameraId): Promise<void> {
    try {
      const camera = await this.openCamera(target);
      // Pause, backgrounding, a mode change or a photo from the other camera may have come meanwhile.
      if (!this.watching() || this.holds || this.state.settings.stationCamera !== target) {
        camera.stop();
        return;
      }
      this.camera = camera;
      this.lost.delete(target);
      this.denied.delete(target);
      camera.onLost(() => this.cameraLost(camera, target));
      this.update({ preview: camera.stream });
      // The detector outlives a pause of the camera, so that somebody who is still
      // there is not reported as having entered again.
      this.detector ??= this.deps.detectorFactory(this.stationFrames(camera), {
        onEvent: (name, data) => this.queueEvent(target, name, data),
        onPresence: (motion) => this.update({ motion }),
      });
    } catch {
      this.lost.add(target);
      this.retryCamera();
    } finally {
      this.changed();
    }
  }

  /** The camera the detector looks through: whichever one the station holds now. */
  private stationFrames(first: CameraHandle): CameraHandle {
    const current = () => {
      if (!this.camera) throw new DOMException("station paused", "InvalidStateError");
      return this.camera;
    };
    return {
      stream: first.stream,
      snapshot: async (maxWidth) => current().snapshot(maxWidth),
      ready: async () => current().ready(),
      still: async (maxSide) => current().still(maxSide),
      pixels: async () => current().pixels(),
      onLost: () => {},
      stop: () => {},
    };
  }

  /** Runs `work` with the station camera released, and takes it back however it ends. */
  private async withStationPaused<T>(work: () => Promise<T>): Promise<T> {
    this.holds++;
    try {
      this.camera?.stop();
      this.camera = null;
      this.update({ preview: null });
      return await work();
    } finally {
      this.holds--;
      // Not awaited: the answer must not wait for the preview to come back.
      void this.syncStation();
    }
  }

  /**
   * The camera `target` for one capture. The station camera is used as it is; any
   * other is opened for this capture only, with the station paused (a phone runs
   * one camera at a time).
   */
  private async withCamera<T>(target: CameraId, signal: AbortSignal, work: (camera: CameraHandle) => Promise<T>): Promise<T> {
    if (this.opening) await bounded(this.opening, CAMERA_TIMEOUT_MS, signal);
    if (this.camera && this.state.settings.stationCamera === target) return work(this.camera);
    return this.withStationPaused(async () => {
      const camera = await this.openCamera(target, signal);
      try {
        const result = await work(camera);
        this.lost.delete(target);
        return result;
      } finally {
        camera.stop();
      }
    });
  }

  private stopStation() {
    if (this.cameraRetry) clearTimeout(this.cameraRetry);
    this.cameraRetry = null;
    this.detector?.stop();
    this.detector = null;
    this.camera?.stop();
    this.camera = null;
    this.update({ preview: null, motion: false });
  }

  private cameraLost(camera: CameraHandle, target: CameraId) {
    if (this.camera !== camera) return;
    this.lost.add(target);
    this.stopStation();
    this.changed();
    this.retryCamera();
  }

  private retryCamera() {
    if (this.cameraRetry) clearTimeout(this.cameraRetry);
    this.cameraRetry = setTimeout(() => {
      this.cameraRetry = null;
      void this.syncStation();
    }, CAMERA_RETRY_MS);
  }

  // --- events ------------------------------------------------------------------

  /** Events go out one at a time so that "entered" can never overtake "left". */
  private queueEvent(target: CameraId, name: string, data: Record<string, unknown>) {
    this.emitting = this.emitting.then(() => this.emitEvent(target, name, data)).catch(() => {});
  }

  private async emitEvent(target: CameraId, name: string, data: Record<string, unknown>) {
    const camera = this.camera;
    if (!camera || this.state.settings.stationCamera !== target) return;
    const media: EventMedia[] = [];
    let mediaError: string | undefined;
    // A capture already running keeps the indicator and the camera to itself.
    if (this.hub.wantsSnapshot(target) && !this.state.capture) {
      const controller = this.newOperation();
      try {
        this.update({ capture: { target, kind: "photo" } });
        this.showPhoto();
        const shot = await bounded(camera.snapshot(EVENT_SNAPSHOT_WIDTH), CAMERA_TIMEOUT_MS, controller.signal);
        const mediaId = await this.upload(target, shot.blob, controller.signal);
        media.push({ mediaId, mime: shot.blob.type, role: "snapshot" });
      } catch {
        mediaError = "media_upload_failed";
      } finally {
        this.operations.delete(controller);
        this.update({ capture: null });
      }
    }
    // Pressing pause while the snapshot was on its way drops the whole event.
    if (this.state.settings.paused) return;
    await this.hub.emit({ name, target, data: { target, ...data, media, ...(mediaError ? { mediaError } : {}) } });
  }

  // --- talk to the agent -------------------------------------------------------

  /**
   * What the "talk" state machine needs from the phone. A question is the
   * person's own act, so holding the button is the consent: no prompt. The
   * privacy pause and leaving the foreground still stop it.
   */
  talkHost(): TalkHost {
    return {
      info: () => this.withTicket((api) => api.info()),
      start: (turn) => this.withTicket((api) => api.start(turn)),
      turn: (turnId) => this.withTicket((api) => api.turn(turnId)),
      stop: (turnId) => this.withTicket((api) => api.stop(turnId)),
      record: (stop, cancel) => this.recordQuestion(stop, cancel),
      listen: (stop, cancel, onText) => this.listenToQuestion(stop, cancel, onText),
      upload: (audio, signal) => this.upload("mic", audio, signal, "talk"),
      say: (text, signal) => this.speak(text, undefined, signal),
      play: (mediaPath, signal) => this.playSound(mediaPath, signal),
      wait: (ms, signal) =>
        new Promise((resolve) => {
          const timer = setTimeout(resolve, ms);
          signal.addEventListener("abort", () => {
            clearTimeout(timer);
            resolve();
          });
        }),
    };
  }

  private talkTicket: { value: string; expiresAt: number } | null = null;

  /** Runs a talk call with a valid ticket, renewing an expired one once. */
  private async withTicket<T>(
    run: (api: ReturnType<typeof talkRequests>, ticket: string, apiBase: string) => Promise<T>,
  ): Promise<T> {
    for (let renewed = false; ; renewed = true) {
      if (!this.identity) throw new AdlError("offline");
      let ticket: string;
      if (this.connection) {
        ticket = await this.connection.getTicket();
      } else {
        // Not started yet: the agents can be listed before the Node goes live.
        if (!this.talkTicket || this.talkTicket.expiresAt - Date.now() < 60_000) {
          const session = await openSession(this.deps.fetchImpl, this.identity, this.moved);
          this.talkTicket = { value: session.ticket, expiresAt: Date.now() + session.expiresInSec * 1000 };
        }
        ticket = this.talkTicket.value;
      }
      try {
        const { apiBase } = this.identity;
        return await run(talkRequests(this.deps.fetchImpl, apiBase, ticket), ticket, apiBase);
      } catch (error) {
        if (renewed || !(error instanceof GatewayError) || error.code !== "invalid_ticket") throw error;
        this.connection?.dropTicket();
        this.talkTicket = null;
      }
    }
  }

  private recordQuestion(stop: AbortSignal, cancel: AbortSignal): Promise<Blob> {
    return this.ownQuestion(cancel, (signal) => this.record(TALK_MAX_SEC, signal, stop));
  }

  /** The same question, turned into words by the browser: no sound leaves the page's hands. */
  private listenToQuestion(stop: AbortSignal, cancel: AbortSignal, onText: (text: string) => void): Promise<string> {
    return this.ownQuestion(cancel, (signal) => this.recognise({ seconds: TALK_MAX_SEC, signal, stop, onText }));
  }

  /** Runs the capture of a question the person is asking, with its indicator and interruptions. */
  private async ownQuestion<T>(cancel: AbortSignal, capture: (signal: AbortSignal) => Promise<T>): Promise<T> {
    if (this.state.settings.paused) throw new AdlError("privacy_mode");
    if (!this.visible) throw new AdlError("not_in_foreground");
    if (this.state.capture) throw new AdlError("capability_busy");
    // A new question: whatever the agent is saying stops, or the microphone would hear it.
    this.voices.forEach((voice) => voice.abort(new AdlError("capability_busy")));
    const controller = this.newOperation();
    const drop = () => controller.abort(new DOMException("cancelled", "AbortError"));
    cancel.addEventListener("abort", drop);
    this.update({ capture: { target: "mic", kind: "audio" } });
    try {
      // Called before any await, so that it is still inside the tap on the button.
      const result = await capture(controller.signal);
      controller.signal.throwIfAborted();
      this.denied.delete("mic");
      return result;
    } catch (error) {
      if (controller.signal.aborted) throw controller.signal.reason;
      if ((error as Error)?.name === "NotAllowedError") {
        this.denied.add("mic");
        this.changed();
      }
      throw error;
    } finally {
      cancel.removeEventListener("abort", drop);
      this.operations.delete(controller);
      this.update({ capture: null });
    }
  }

  /** The browser's recognition; one that cannot start stops being offered. */
  private async recognise(options: Parameters<NonNullable<MediaBackend["listen"]>>[0]): Promise<string> {
    const listen = this.deps.media.listen;
    try {
      if (!listen) throw new RecognitionError("unavailable", "no speech recognition");
      return await listen(options);
    } catch (error) {
      if (error instanceof RecognitionError && error.reason === "unavailable") {
        this.saveSettings({ recognition: false });
        this.changed();
      }
      throw error;
    }
  }

  // --- hardware, never waited on for ever ----------------------------------------

  private openCamera(target: CameraId, signal?: AbortSignal): Promise<CameraHandle> {
    // A camera that opens after we gave up is closed at once.
    return bounded(this.deps.media.openCamera(facingOf(target)), CAMERA_TIMEOUT_MS, signal, (late) => late.stop());
  }

  private record(seconds: number, signal: AbortSignal, stop?: AbortSignal): Promise<Blob> {
    // Its own signal, so that giving up also switches the microphone off.
    const own = new AbortController();
    const forward = () => own.abort(signal.reason);
    if (signal.aborted) forward();
    else signal.addEventListener("abort", forward, { once: true });
    const work = this.deps.media.record(seconds, own.signal, stop);
    return bounded(work, seconds * 1000 + RECORD_GRACE_MS, signal)
      .catch((error: unknown) => {
        own.abort(error);
        throw error;
      })
      .finally(() => signal.removeEventListener("abort", forward));
  }

  // --- tools ---------------------------------------------------------------------

  async callTool(name: string, target: string, args: Record<string, unknown>, context: ToolContext): Promise<ToolOutput> {
    const child = this.getManifest().children.find((c) => c.id === target);
    if (!child || !(name in child.capabilities)) throw new AdlError("unknown_target");
    const id = child.id;
    if (name === "device.status") return this.status(id);

    this.guard(id);
    const controller = this.newOperation();
    // The prompt of this call closes by itself on abort; another call's stays.
    const cancel = () => controller.abort(context.signal.reason);
    context.signal.addEventListener("abort", cancel);
    try {
      switch (name) {
        case "camera.snapshot":
          return await this.snapshot(id as CameraId, args, context.consent, controller.signal);
        case "camera.burst":
          return await this.watch(id as CameraId, args, context.consent, controller.signal);
        case "mic.record":
          return await this.recordAudio(args, context.consent, controller.signal);
        case "mic.transcribe":
          return await this.transcribe(args, context.consent, controller.signal);
        case "speaker.say":
          return await this.say(args, controller.signal);
        case "speaker.play":
          return await this.play(args, controller.signal);
        default:
          return await this.show(args, controller.signal);
      }
    } catch (error) {
      // Report why it was interrupted, not the browser error that followed.
      if (controller.signal.aborted) throw controller.signal.reason;
      if (error instanceof GatewayError) throw new AdlError("media_upload_failed");
      if ((error as Error)?.name === "TimeoutError") throw new AdlError("timeout");
      if ((error as Error)?.name === "NotAllowedError") throw new AdlError("permission_denied");
      throw error;
    } finally {
      context.signal.removeEventListener("abort", cancel);
      this.operations.delete(controller);
    }
  }

  private newOperation(): AbortController {
    const controller = new AbortController();
    this.operations.add(controller);
    return controller;
  }

  private guard(id: ChildId) {
    const { paused } = this.state.settings;
    if (paused) throw new AdlError("privacy_mode");
    if (!this.visible) throw new AdlError("not_in_foreground");
    if (!this.state.started) throw new AdlError("offline");
    if (this.denied.has(id)) throw new AdlError("permission_denied");
    if (this.lost.has(id)) throw new AdlError("offline");
  }

  private async status(id: ChildId): Promise<ToolOutput> {
    const extra = (await this.deps.readStatus?.()) ?? {};
    const permissions: Record<string, string> = {};
    if (isCamera(id)) permissions.camera = await this.deps.media.permissionState("camera");
    if (id === "mic") permissions.microphone = await this.deps.media.permissionState("microphone");
    const state = this.childState(id);
    return { structuredContent: { state, ...extra, permissions }, text: `${id} is ${state}` };
  }

  /** Shows a prompt and waits for the answer; only one can be on screen. */
  private ask(
    prompt: Prompt extends infer P ? (P extends Prompt ? Omit<P, "id"> : never) : never,
    timeoutMs: number,
    signal: AbortSignal,
  ): Promise<{ choice?: string; accepted: boolean; timedOut?: boolean }> {
    if (this.settle) throw new AdlError("capability_busy");
    signal.throwIfAborted();
    return new Promise((resolve) => {
      const dismiss = () => finish({ accepted: false });
      const finish = (answer: { choice?: string; accepted: boolean; timedOut?: boolean }) => {
        clearTimeout(timer);
        signal.removeEventListener("abort", dismiss);
        this.settle = null;
        this.update({ prompt: null });
        resolve(answer);
      };
      const timer = setTimeout(() => finish({ accepted: false, timedOut: true }), timeoutMs);
      this.settle = finish;
      signal.addEventListener("abort", dismiss, { once: true });
      this.update({ prompt: { ...prompt, id: ++this.promptCounter } as Prompt });
    });
  }

  /** The person's answer to the prompt on screen. */
  answer(accepted: boolean, choice?: string): void {
    this.settle?.({ accepted, choice });
  }

  /** Asks before a capture, unless both the phone's own switch and the Gateway say not to. */
  private async consent(
    action: "camera.snapshot" | "camera.burst" | "mic.record" | "mic.transcribe",
    target: ChildId,
    consent: ToolContext["consent"],
    signal: AbortSignal,
    seconds?: number,
  ) {
    if (this.unattended(target) && consent === "granted") return;
    const answer = await this.ask({ kind: "consent", action, target, seconds }, CONSENT_TIMEOUT_MS, signal);
    signal.throwIfAborted();
    if (answer.timedOut) throw new AdlError("timeout");
    if (!answer.accepted) throw new AdlError("user_declined");
    this.guard(target);
  }

  /**
   * Uploads a capture. An expired ticket is renewed once; "too many requests" and
   * "temporarily off" are retried after a short wait, within the tool call's patience.
   */
  private async upload(target: ChildId, blob: Blob, signal: AbortSignal, purpose?: "talk"): Promise<string> {
    let renewed = false;
    for (let attempt = 0; ; attempt++) {
      if (!this.identity || !this.connection) throw new AdlError("offline");
      const ticket = await this.connection.getTicket();
      signal.throwIfAborted();
      try {
        const { mediaId } = await uploadMedia(
          this.deps.fetchImpl,
          this.identity.apiBase,
          ticket,
          target,
          blob,
          signal,
          purpose,
        );
        return mediaId;
      } catch (error) {
        if (!(error instanceof GatewayError)) throw error;
        if (error.code === "invalid_ticket" && !renewed) {
          renewed = true;
          this.connection?.dropTicket();
          continue;
        }
        const wait = error.retryAfterMs ?? backoffMs(attempt);
        if ((error.status !== 429 && error.status !== 503) || attempt >= 2 || wait > MAX_UPLOAD_WAIT_MS) throw error;
        await new Promise((resolve) => setTimeout(resolve, wait));
        signal.throwIfAborted();
      }
    }
  }

  /** Keeps the "taking a picture" banner up long enough to be noticed: nobody was asked. */
  private showPhoto() {
    clearTimeout(this.photoTimer);
    this.update({ photoNotice: true });
    this.photoTimer = setTimeout(() => this.update({ photoNotice: false }), PHOTO_NOTICE_MS);
  }

  private async snapshot(
    target: CameraId,
    args: Record<string, unknown>,
    consent: ToolContext["consent"],
    signal: AbortSignal,
  ): Promise<ToolOutput> {
    await this.consent("camera.snapshot", target, consent, signal);
    if (this.state.capture) throw new AdlError("capability_busy");
    const maxWidth = Math.min(Number(args.maxWidth) || SNAPSHOT_MAX_WIDTH, SNAPSHOT_MAX_WIDTH);
    this.update({ capture: { target, kind: "photo" } });
    this.showPhoto();
    try {
      return await this.withCamera(target, signal, async (camera) => {
        signal.throwIfAborted();
        const shot = await bounded(camera.snapshot(maxWidth), CAMERA_TIMEOUT_MS, signal);
        signal.throwIfAborted();
        const capturedAt = new Date().toISOString();
        const mediaId = await this.upload(target, shot.blob, signal);
        // An extra member, which receivers may ignore (ADL), so the agent need not guess.
        const warning = shot.black ? { warning: "picture_black" } : {};
        return {
          structuredContent: { mediaId, mime: shot.blob.type, width: shot.width, height: shot.height, capturedAt, ...warning },
          text: shot.black
            ? `Photo ${shot.width}x${shot.height} taken, but the picture is black: the lens may be covered or the place is dark`
            : `Photo ${shot.width}x${shot.height} taken`,
        };
      });
    } finally {
      this.update({ capture: null });
    }
  }

  /** The person's Stop button: ends the observation; what was seen is still sent. */
  stopWatching(): void {
    this.burst?.stop.abort();
  }

  private async watch(
    target: CameraId,
    args: Record<string, unknown>,
    consent: ToolContext["consent"],
    signal: AbortSignal,
  ): Promise<ToolOutput> {
    const asked = { seconds: Math.round(Number(args.seconds)), count: Math.round(Number(args.count)) };
    if (!(asked.seconds >= 1 && asked.seconds <= 30)) throw new InvalidArguments("seconds must be between 1 and 30");
    if (!(asked.count >= 2 && asked.count <= 16)) throw new InvalidArguments("count must be between 2 and 16");
    const seconds = Math.min(asked.seconds, BURST_LIMITS.maxSeconds);
    const count = Math.min(asked.count, BURST_LIMITS.maxCount);
    const maxSide = Math.min(Number(args.maxWidth) || BURST_WIDTH, BURST_LIMITS.maxWidth);

    // One question for the whole observation.
    await this.consent("camera.burst", target, consent, signal, seconds);
    if (this.state.capture) throw new AdlError("capability_busy");
    this.update({ capture: { target, kind: "watch", seconds } });
    const stop = new AbortController();
    try {
      return await this.withCamera(target, signal, async (camera) => {
        await bounded(camera.ready(), CAMERA_TIMEOUT_MS, signal);
        signal.throwIfAborted();
        this.burst = { signal, stop };
        const capturedAt = new Date().toISOString();
        this.update({
          capture: { target, kind: "watch", seconds, endsAt: Date.now() + seconds * 1000, preview: camera.stream },
        });
        let black = 0;
        const result = await runBurst({
          seconds,
          count,
          stop: stop.signal,
          cancel: signal,
          grab: async () => {
            const shot = await bounded(camera.still(maxSide), CAMERA_TIMEOUT_MS, signal);
            if (shot.black) black++;
            return shot.blob;
          },
          upload: (blob) => this.upload(target, blob, signal),
        });
        // Fewer than two pictures show no change: say why instead.
        if (result.frames.length < 2) {
          if (stop.signal.reason instanceof AdlError) throw stop.signal.reason;
          throw new AdlError(result.ended === "stopped" ? "user_declined" : "offline");
        }
        const frames = result.frames.map(({ sent, offsetMs }) => ({ mediaId: sent, offsetMs }));
        const partial = result.ended !== "complete";
        const dark = black === frames.length;
        return {
          structuredContent: {
            frames,
            seconds: result.seconds,
            capturedAt,
            ...(partial ? { partial: true } : {}),
            ...(dark ? { warning: "picture_black" } : {}),
          },
          text:
            `Watched ${result.seconds} s: ${frames.length} pictures` +
            (partial ? " (ended early)" : "") +
            (dark ? ", all black: the lens may be covered or the place is dark" : ""),
        };
      });
    } finally {
      this.burst = null;
      this.update({ capture: null });
    }
  }

  private async recordAudio(
    args: Record<string, unknown>,
    consent: ToolContext["consent"],
    signal: AbortSignal,
  ): Promise<ToolOutput> {
    const seconds = Math.round(Number(args.seconds));
    if (!(seconds >= 1 && seconds <= 60)) throw new InvalidArguments("seconds must be between 1 and 60");
    await this.consent("mic.record", "mic", consent, signal, seconds);
    if (this.state.capture) throw new AdlError("capability_busy");
    this.update({ capture: { target: "mic", kind: "audio", endsAt: Date.now() + seconds * 1000 } });
    try {
      const capturedAt = new Date().toISOString();
      const blob = await this.record(seconds, signal);
      signal.throwIfAborted();
      const mediaId = await this.upload("mic", blob, signal);
      return {
        structuredContent: { mediaId, mime: blob.type, seconds, capturedAt },
        text: `Recorded ${seconds} s of audio`,
      };
    } finally {
      this.update({ capture: null });
    }
  }

  private async transcribe(
    args: Record<string, unknown>,
    consent: ToolContext["consent"],
    signal: AbortSignal,
  ): Promise<ToolOutput> {
    const seconds = Math.round(Number(args.seconds));
    if (!(seconds >= 1 && seconds <= 60)) throw new InvalidArguments("seconds must be between 1 and 60");
    const language = typeof args.language === "string" ? args.language : undefined;
    await this.consent("mic.transcribe", "mic", consent, signal, seconds);
    if (this.state.capture) throw new AdlError("capability_busy");
    this.update({ capture: { target: "mic", kind: "audio", endsAt: Date.now() + seconds * 1000 } });
    try {
      const capturedAt = new Date().toISOString();
      const words = await this.recognise({ seconds, language, signal });
      signal.throwIfAborted();
      const text = words.slice(0, MAX_TRANSCRIPT);
      return {
        structuredContent: { text, seconds, capturedAt, ...(language ? { language } : {}) },
        // The words are the person's: they go in the result, never in a log or a summary.
        text: text ? "Transcribed what was heard" : "Nothing was understood",
      };
    } finally {
      this.update({ capture: null });
    }
  }

  private async say(args: Record<string, unknown>, signal: AbortSignal): Promise<ToolOutput> {
    const text = String(args.text ?? "").slice(0, 1000);
    const language = typeof args.language === "string" ? args.language : undefined;
    await this.voiced(signal, (own) => this.speak(text, language, own));
    return { structuredContent: { spoken: true }, text: "Spoken" };
  }

  private async play(args: Record<string, unknown>, signal: AbortSignal): Promise<ToolOutput> {
    const { mediaPath } = args;
    if (!isSoundPath(mediaPath)) throw new InvalidArguments("mediaPath must be a path under /v1/devices/media/");
    try {
      await this.voiced(signal, (own) => this.playSound(mediaPath, own));
    } catch (error) {
      // Not an upload: the catch-all of `callTool` would name it as one.
      if (error instanceof GatewayError) throw new Error(`sound not available: ${error.code}`);
      // Sound still locked is not a refusal by the person: a plain failure lets the Gateway use `speaker.say`.
      if ((error as Error)?.name === "NotAllowedError") throw new Error("sound is locked");
      throw error;
    }
    return { structuredContent: { played: true }, text: "Played" };
  }

  /** Runs what a tool call says, stopping it also when the person starts a question. */
  private async voiced(signal: AbortSignal, run: (signal: AbortSignal) => Promise<void>): Promise<void> {
    if (this.state.capture?.kind === "audio") throw new AdlError("capability_busy");
    const own = new AbortController();
    const forward = () => own.abort(signal.reason);
    if (signal.aborted) forward();
    else signal.addEventListener("abort", forward, { once: true });
    this.voices.add(own);
    try {
      await run(own.signal);
      own.signal.throwIfAborted();
    } catch (error) {
      throw own.signal.aborted ? own.signal.reason : error;
    } finally {
      this.voices.delete(own);
      signal.removeEventListener("abort", forward);
    }
  }

  /** Waits for the sound before this one; giving up is immediate on abort. */
  private queued(signal: AbortSignal, run: () => Promise<void>): Promise<void> {
    const result = this.sound.then(() => {
      signal.throwIfAborted();
      return run();
    });
    this.sound = result.catch(() => {});
    return bounded(result, SOUND_TIMEOUT_MS, signal);
  }

  private speak(text: string, language: string | undefined, signal: AbortSignal): Promise<void> {
    return this.queued(signal, () => this.deps.media.say(text, language, signal));
  }

  private playSound(mediaPath: string, signal: AbortSignal): Promise<void> {
    return this.queued(signal, async () => {
      // The sound lives in this variable only, and goes away once heard.
      const sound = await this.withTicket((_, ticket, apiBase) =>
        fetchSound(this.deps.fetchImpl, apiBase, ticket, mediaPath, signal),
      );
      signal.throwIfAborted();
      await this.deps.media.play(sound, signal);
    });
  }

  private async show(args: Record<string, unknown>, signal: AbortSignal): Promise<ToolOutput> {
    const text = String(args.text ?? "").slice(0, 2000);
    const options = Array.isArray(args.options) ? args.options.slice(0, 4).map((o) => String(o).slice(0, 120)) : [];
    const timeout = Math.min(Math.max(Number(args.timeoutSec) || DISPLAY_TIMEOUT_SEC, 1), 600);
    const answer = await this.ask({ kind: "display", text, options }, timeout * 1000, signal);
    signal.throwIfAborted();
    return answer.choice !== undefined
      ? { structuredContent: { choice: answer.choice, dismissed: false }, text: "The person chose an option" }
      : { structuredContent: { dismissed: true }, text: "Dismissed without a choice" };
  }
}
