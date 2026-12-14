---
title: Export a chat as PDF
sidebar_position: 5
description: Download a chat-ui conversation as a readable PDF, optionally with the model reasoning and tool calls, plus every uploaded and generated file.
---

# Export a chat as PDF

Any chat can be downloaded as a **PDF that is easy to read, keep or share**:
questions and answers keep their formatting (headings, lists, tables, code),
and the files of the chat are listed where they appeared and again at the
end. It is meant for users who need to archive an analysis, attach it to a
ticket or send it to someone without access to AION.

## How to export

1. Open the export dialog from either place:
   - the **Esporta chat** (*Export chat*) button in the chat header, left of
     the button that opens the right panel (shown once the chat has messages;
     on narrow screens only its icon);
   - the chat's **⋯** menu in the sidebar → **Esporta in PDF** (*Export as PDF*).
2. Pick what to add. By default the PDF holds only the questions and the
   answers; two switches, both off, add:
   - **Ragionamento** (*reasoning*): how the model worked its way to each answer;
   - **Chiamate agli strumenti** (*tool calls*): every tool the agent used, with
     its input and output (long payloads are cut).
3. **Scarica PDF** (*Download PDF*) saves `<chat title>-<date>.pdf`.

The PDF uses the language of the chat-ui and the reader's time zone for dates.

## What the PDF contains

| Part | Content |
|---|---|
| Opening | Tenant logo (with "Powered by AION", see [branding](../configuration/branding.md)), chat title, agent, creation and export date, number of questions, which extras are included |
| Each question | A rule, the "You" label in the brand colour, the text on a light brand-tinted band with a coloured bar, the attached files (name, type, size) |
| Each answer | The agent name, the answer markdown; charts drawn where the answer showed them; generated files flagged where the agent produced them; reasoning (italic, light grey, with a thin grey bar) and tool calls (labelled monospace boxes) in place, if chosen |
| Closing "files" section | Tables grouped as **uploaded by the user**, **documents**, **images** and **scripts and code**: name, session path, type, size, message number. Images still on disk get a preview |
| Every page | Header with the title (from page 2), footer with the export date and "page x of y" |

**Why a closing files section:** in a long chat files are scattered across many
answers; listing them in one place makes the PDF usable as an index of what
was produced. Files deleted from the session are still listed, marked as no
longer available.

**Files found only on disk:** scripts and outputs written by sandbox tools are
not recorded in the chat history. The export also reads the session folder
(`uploads/`, `workspace/` and the files at the session root, as the chat-ui
files panel does; `derived/`, hidden files and tooling folders such as
`node_modules/` are skipped, at most 500 files) and adds the files the history
does not mention, with "—" as message number
([`session_files.py`](../../src/chat_export/session_files.py)).

**Charts:** charts of the `charts` tools are part of the answer, so they are
exported even without the tool-call option. They are drawn as vector line or
bar charts (area charts as lines), thinned to 160 points, with the query and
the axis label as caption. A chart whose data is no longer stored is skipped
(listed as a note when tool calls are included).

**What is never exported:** internal and hidden messages (the export reads the
same history chat-ui shows), live-only indicators, and the file contents
themselves (the PDF lists files, it does not embed them, except image
previews).

## API

`GET /chat-ui/conversations/{conv_id}/export.pdf` (scope `conversations:read`,
owner only, 404 otherwise) returns `application/pdf` as an attachment.

| Query parameter | Default | Meaning |
|---|---|---|
| `include_reasoning` | `false` | Add the model reasoning |
| `include_tools` | `false` | Add tool calls with input and output |
| `lang` | `en` | Labels: `it`, `en`, `de`, `es`, `fr` (others fall back to English) |
| `tz` | `UTC` | IANA zone of the printed dates; an unknown zone falls back to UTC |

```bash
curl -H "X-Api-Key: $AION_KEY" -o chat.pdf \
  "https://aion.example.com/api/chat-ui/conversations/<id>/export.pdf?include_tools=true&lang=it&tz=Europe/Rome"
```

## How it works

```mermaid
flowchart LR
    A[chat-ui dialog] -->|GET export.pdf| B[chat_ui.py route]
    B --> C[chat history rows]
    C --> D[build_chat_export]
    D --> E[render_chat_pdf]
    E -->|application/pdf| A
```

- [`src/chat_export/document.py`](../../src/chat_export/document.py) formats the
  history into a format-neutral `ChatExportDocument` (turns, blocks, uploaded
  and generated files). A second format (e.g. DOCX or Markdown) would reuse it.
- [`src/chat_export/pdf.py`](../../src/chat_export/pdf.py) lays it out with
  reportlab. Markdown is converted with Python-Markdown after a small
  normalisation (blank line before lists/tables, 2-3 space nesting mapped to
  4), because models write CommonMark that Python-Markdown reads more strictly.
- Rendering runs in a worker thread: long chats with images are CPU-bound.

**Fonts.** The backend image installs `fonts-dejavu-core` (DejaVu Sans and Sans
Mono: accents, Greek, Cyrillic, arrows, code). Without it the export falls back
to the Vera fonts bundled with reportlab and Courier. Characters the font
cannot draw, typically emoji, are dropped instead of printing empty boxes.
`AION_PDF_FONT_DIR` points the export to another folder with the DejaVu files.

## Troubleshooting

### Some symbols are missing or shown as "?"

**Cause:** the backend runs without DejaVu (local development, custom image),
so the Vera fallback covers Latin text only.
**Solution:** install `fonts-dejavu-core`, or set `AION_PDF_FONT_DIR` to a
folder with `DejaVuSans*.ttf` and `DejaVuSansMono*.ttf`.

### "This chat has no messages to export yet"

The chat has not been saved yet (a new chat before its first answer), so the
route answers 404.

## Related documents

- [Using the chat](../user-guide/using-the-chat.md)
- [chat-ui](chat-ui.md)
- [Tenant branding](../configuration/branding.md)
