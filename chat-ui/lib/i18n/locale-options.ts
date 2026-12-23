import type { Locale } from "./i18n-store";

export const LOCALE_OPTIONS: ReadonlyArray<{
  code: Locale;
  name: string;
}> = [
  { code: "it", name: "Italiano" },
  { code: "en", name: "English" },
  { code: "es", name: "Español" },
  { code: "fr", name: "Français" },
  { code: "de", name: "Deutsch" },
];

export function localeOption(code: Locale) {
  return LOCALE_OPTIONS.find((opt) => opt.code === code) ?? LOCALE_OPTIONS[1];
}
