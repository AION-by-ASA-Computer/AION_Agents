/**
 * Styles of the posters, in the order they must load: the Agents look first, then what the other pages add or change.
 * Same files as AION Desktop (`ui/src/screens/agents/agents.css`, `ui/src/components/poster/poster.css`): keep them aligned.
 * Import this and not `poster.css` alone: with two separate imports the order would depend on which page opens first.
 */
import './agents.css'
import './poster.css'
