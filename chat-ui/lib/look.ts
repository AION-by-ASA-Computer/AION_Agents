/**
 * Colours and symbols a user can give to agents, projects and automations.
 *
 * Role: closed lists of ids stored by the backend (never CSS or SVG). They mirror
 * `src/ui_look.py`, which refuses anything else, and are the same ids AION Desktop
 * uses; `src/test/test_ui_look.py` checks that the two files agree. How each id is
 * drawn lives in `components/poster/look.tsx`.
 */
export const CARD_COLORS = [
  "red", "orange", "ochre", "green", "teal", "blue", "violet", "plum", "graphite",
] as const;
/** Id of one of {@link CARD_COLORS}. */
export type CardColor = (typeof CARD_COLORS)[number];

/** `sparkles` belongs to the agents shipped by AION: the editor does not offer it. */
export const AGENT_SYMBOLS = [
  "sparkles", "bot", "calculator", "mail", "languages", "graduation-cap", "users", "file-text", "lightbulb",
  "chart-column", "calendar", "scale", "pen-line", "book-open", "briefcase", "house", "heart-pulse",
  "shopping-cart", "megaphone", "plane", "leaf", "camera", "music", "wrench", "code",
] as const;
/** Id of one of {@link AGENT_SYMBOLS}. */
export type AgentSymbol = (typeof AGENT_SYMBOLS)[number];
