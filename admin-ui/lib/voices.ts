/**
 * How the voice menus of the integrated text to speech name and group voices,
 * shared by Settings → Audio and the speaker port form.
 */

/** Key under `admin_settings.tts.languages` for each native language code. */
const LANGUAGE_KEYS: Record<string, string> = { it: "italian", en: "english", fr: "french", de: "german", es: "spanish" };

export const languageName = (t: (key: string) => string, code: string) =>
  LANGUAGE_KEYS[code] ? t(`admin_settings.tts.languages.${LANGUAGE_KEYS[code]}`) : code;

/** `aion_` marks AION's own voices on disk; people see only the name. */
export const voiceName = (name: string) =>
  name
    .replace(/^aion_/, "")
    .split("_")
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1))
    .join(" ");

/** Voices of the model's language first, then the ones that may have an accent. */
export function groupVoices<V extends { language: string }>(voices: V[], language: string) {
  return {
    own: voices.filter((v) => v.language === language),
    foreign: voices.filter((v) => v.language !== language),
  };
}
