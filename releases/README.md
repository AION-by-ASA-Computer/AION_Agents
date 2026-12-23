# Release notes

Customer-facing release notes of AION Agents, in Italian (primary) and English.
They are published as the changelog on https://docs.aion-asa.com/changelog/agents/
and each release also becomes a **draft** news item (approved by hand before it goes
to the website and the newsletter).

## For every `feat` / `fix` pull request

Add one file in `releases/next/`, named after your change (e.g. `releases/next/projects-export.md`):

```
type: added
highlight: true
it: Puoi esportare un progetto intero in un archivio.
en: You can export a whole project as an archive.
---
type: fixed
it: Il download dei file con accenti nel nome funziona.
en: Downloading files with accented names works.
```

| Key | Meaning |
|-----|---------|
| `type` | `added`, `changed`, `fixed`, `security`; also `title`, `summary`, `upgrade` (see below) |
| `it`, `en` | One line each, both required. Write for the people who use or run AION, not for developers |
| `highlight` | `true` puts the line in the announcement (news and newsletter) |

- `type: title` names the release, `type: summary` is its one-sentence introduction.
- `type: upgrade` is something an administrator must do when updating.
- A change nobody outside the team can notice needs no file: add the `skip-changelog` label to the PR.
- **Security:** the repository and the site are public. Never describe an unpatched
  weakness, and never name customers, internal hosts or registries.

## At release time (automatic)

1. On the release-please PR, CI turns `releases/next/` into `releases/X.Y.Z.md` and
   `releases/X.Y.Z.en.md`. Edit the fragments, not these files: they are regenerated.
2. Merging the release PR publishes the changelog and sends the draft news to the
   AION Control Plane.
3. An operator reviews and publishes the news in cpadmin.

Tooling: `scripts/release_notes.py`. Workflows: `changelog.yml`, `release-please.yml`.
