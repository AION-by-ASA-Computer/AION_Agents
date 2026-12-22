/**
 * Which installed voice the phone speaks with when the sound does not come from
 * the server. Browsers only give a name and an identifier, so quality is read
 * from the words the platforms put there; a voice chosen by the person wins.
 */

/** The parts of `SpeechSynthesisVoice` used here. */
export type Voice = { voiceURI: string; name: string; lang: string; default?: boolean };

const primary = (lang: string) => lang.toLowerCase().split(/[-_]/)[0];

/** Higher is better. */
function quality(voice: Voice): number {
  const id = `${voice.voiceURI} ${voice.name}`.toLowerCase();
  if (/premium/.test(id)) return 5;
  if (/enhanced|neural|natural|online|wavenet/.test(id)) return 4;
  if (/google/.test(id)) return 3;
  // Apple's joke voices and the robotic "Eloquence" family come last.
  if (/eloquence|speech\.synthesis/.test(id)) return 0;
  if (/compact/.test(id)) return 1;
  return 2;
}

/** The installed voices of a language, best first; the exact region and the system's own break ties. */
export function voicesFor<T extends Voice>(voices: readonly T[], language: string): T[] {
  const wanted = language.toLowerCase().replace("_", "-");
  const exact = (v: T) => (v.lang.toLowerCase().replace("_", "-") === wanted ? 1 : 0);
  return voices
    .filter((v) => primary(v.lang) === primary(language))
    .sort((a, b) => quality(b) - quality(a) || exact(b) - exact(a) || Number(!!b.default) - Number(!!a.default));
}

/** The voice to use: the person's choice when it speaks this language, else the best one. */
export function pickVoice<T extends Voice>(voices: readonly T[], language: string, chosen?: string): T | undefined {
  const usable = voicesFor(voices, language);
  return usable.find((v) => v.voiceURI === chosen) ?? usable[0];
}
