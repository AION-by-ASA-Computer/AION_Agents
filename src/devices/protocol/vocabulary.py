"""Standard names of ADL: classes, tools, media types and consent policies."""

from __future__ import annotations

NODE_CLASSES = ("node", "phone", "desktop")
CHILD_CLASSES = (
    "camera",
    "microphone",
    "speaker",
    "display",
    "sensor",
    "input",
    "actuator",
    "other",
)
BUSES = ("usb", "onvif", "rtsp", "mqtt", "serial", "builtin", "other")
STABLE_IDS = ("serial", "port", "network", "builtin")
CHILD_STATES = ("online", "offline", "error")
INDICATORS = ("hardware", "screen", "none")

# Standard tools. Anything else is a vendor tool (reverse-DNS name).
STANDARD_TOOLS = frozenset(
    {
        "device.status",
        "camera.snapshot",
        "camera.burst",
        "camera.clip",
        "mic.record",
        "mic.transcribe",
        "speaker.say",
        "speaker.play",
        "display.show",
        "sensor.read",
        "location.get",
        "audio.open",
        "audio.flush",
        "audio.close",
        "actuator.set",
    }
)
# Reserved by the protocol: never granted nor called in 1.0.
RESERVED_TOOLS = frozenset({"actuator.set"})
# Tools that read the physical world around a person: they need consent.
CAPTURE_TOOLS = frozenset(
    {
        "camera.snapshot",
        "camera.burst",
        "camera.clip",
        "mic.record",
        "mic.transcribe",
        "location.get",
        "audio.open",
    }
)
# Status is always allowed on an approved child.
ALWAYS_GRANTED = frozenset({"device.status"})

# Consent policies, strictest last. ``effective_policy`` picks the strictest.
CONSENT_STATION = "station"
CONSENT_SESSION = "session"
CONSENT_ASK = "ask"
CONSENT_NEVER = "never"
CONSENT_POLICIES = (CONSENT_STATION, CONSENT_SESSION, CONSENT_ASK, CONSENT_NEVER)

# Accepted uploads and their file extension.
MEDIA_TYPES = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "audio/wav": "wav",
    "audio/ogg": "ogg",
    "audio/webm": "webm",
    "video/mp4": "mp4",
}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_OTHER_BYTES = 25 * 1024 * 1024

SAY_MAX_CHARS = 1000
# A transcript made by the device, or typed for it.
TRANSCRIPT_MAX_CHARS = 4000
DISPLAY_MAX_OPTIONS = 4
CLIP_MAX_SECONDS = 15
RECORD_MAX_SECONDS = 60
# Watching: how long, how many pictures (about one a second) and how large.
WATCH_MIN_SECONDS = 2
WATCH_MAX_SECONDS = 15
# A company camera is a fixed post: it may watch longer than a phone.
WATCH_MAX_SECONDS_COMPANY = 30
WATCH_MIN_FRAMES = 6
WATCH_MAX_FRAMES = 16
WATCH_MAX_SIDE = 768
