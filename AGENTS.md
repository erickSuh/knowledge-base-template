# AGENTS.md — knowledge base rules (curator)

> **Local research agent:** follow [`AGENT_LOCAL.md`](AGENT_LOCAL.md). It is shorter and it is the only rules file you need.
>
> This file is for the **curator**: the owner or a more capable model (e.g. Claude Code). The curator edits pages, merges subjects and applies proposals.

## What this is

A knowledge base about the projects the owner works on and what matters around them: clients and companies, people, decisions, tools, concepts and research. It is read by a small local model (~9B, ~16K-token context), so short pages and precise summaries matter more than detail.

## Language

**English is the base language.** Write every page, summary, log entry and proposal in English, even when the source or the conversation is in Portuguese. Portuguese terms are welcome only in `aliases`, so searches in Portuguese still find the page.

## Structure

```
AGENT_LOCAL.md    short rules for the local agent (read, create research, propose)
index.md          map of all pages (GENERATED: do not edit by hand)
indexes/          per-type indexes (type over 40 pages) and hub indexes (hub over 15 sub-pages) (GENERATED)
log.md            change history (append only)
proposals.md      local-agent suggestions waiting for the curator
raw/              original sources (read only: never change or delete)
wiki/<folder>/    pages, one per subject
templates/        page templates per type
scripts/wiki.py   tool to search, create, update, index and validate
```

## Page types

| type           | folder                 | use for                                          |
|----------------|------------------------|--------------------------------------------------|
| `project`      | `wiki/projects/`       | a project (client or personal)                   |
| `organization` | `wiki/organizations/`  | company, client, employer, community             |
| `person`       | `wiki/people/`         | someone the owner works with (work context only) |
| `decision`     | `wiki/decisions/`      | a technical or career decision, with its reason  |
| `concept`      | `wiki/concepts/`       | technical or domain knowledge                    |
| `tool`         | `wiki/tools/`          | tool, service, library, environment              |
| `research`     | `wiki/research/`       | the result of a research question, with sources  |

Statuses: `active`, `paused`, `done`, `obsolete`.

## One fact, one place

Each fact lives on exactly one page; other pages link to it instead of repeating it. The stack of a project lives on the project (or its sub-page); a decision page links to the project instead of restating the stack. This is what keeps pages from contradicting each other.

## Query

1. `python3 scripts/wiki.py find "terms"`, or read `index.md`.
2. `python3 scripts/wiki.py context <id>` for the relevant pages.
3. Cite pages as `[[id]]`. Ignore obsolete pages unless the question is about the past.

## Update

Golden rule: **one subject = one page**. Search with `find` before creating anything. If a page already exists, edit that page.

- **Create a page** (never create the file by hand):
  `python3 scripts/wiki.py new <type> <id> "Title" --summary "One-line summary" --aliases "synonym, portuguese name"`
  Then fill in the sections of the new file.
- **Edit a page**: change only the right section and keep the rest. Then run `python3 scripts/wiki.py touch <id>`.
  If the summary changed, edit `summary` and run `python3 scripts/wiki.py index`.
- **New information contradicts the old**: replace the text and record the change under "History" with the date. Never leave two contradicting versions.
- **Whole page replaced by another**: `python3 scripts/wiki.py obsolete <old-id> --by <new-id>`
- **Page longer than ~500 words**: split it into smaller pages and link them. The lint warns when this happens.
- **Log the change** (`new` and `obsolete` log by themselves):
  `python3 scripts/wiki.py log update "what changed" --pages id1,id2`
  Valid operations: `create`, `update`, `ingest`, `obsolete`, `merge`, `lint`, `query`.
- **Always at the end**: `python3 scripts/wiki.py lint` must finish with no errors.

## Conflicting information

Three cases:

1. **Newer information replaces older** (deadline moved, stack changed): replace the text and add a dated line to "History", with the source: `- 2026-12-20: MVP deadline moved from 2027-02-15 to 2027-03-10 (raw/2026-12-20-meeting.md)`. A whole page replaced: `obsolete <old> --by <new>`.
2. **Sources disagree and nobody knows yet which is right**: do not pick one. Record it:
   `python3 scripts/wiki.py conflict <id> "backend: Supabase (raw/a.md, 2026-12-12) vs Firebase (raw/b.md, 2026-12-18)"`
   The page gets a `## Conflicts` section; `index`, `find` and `context` flag it with ⚠, so agents report both versions instead of choosing. Ask the owner. When it is decided:
   `python3 scripts/wiki.py resolve <id> <n> "Firebase, confirmed by the owner on 2026-12-20"`
   This removes conflict number `n`, notes the outcome in "History" and logs it. Then fix the main text.
3. **Two pages contradict each other**: keep the fact on the page that owns it (see "One fact, one place"), make the other page link to it, and log a `merge`.

Which source wins: what the owner states directly > original sources in `raw/` > research pages. Between sources of the same kind, the newer one wins. If it is still unclear, it is a conflict (case 2).

The lint warns about conflicts open for more than 14 days and rejects `## Conflicts` lines not shaped like `- [YYYY-MM-DD] ...`.

## Big projects: hubs and sub-pages

When a project has a lot of information, split it into a **hub** and **sub-pages**:

```
wiki/projects/my-app.md              hub: summary, current state, links (up to ~400 words)
wiki/projects/my-app-auth.md         parent: my-app
wiki/projects/my-app-releases.md     parent: my-app
wiki/decisions/my-app-rls-roles.md   parent: my-app
```

- Create a sub-page with `--parent`: `python3 scripts/wiki.py new project my-app-auth "My App: authentication" --summary "..." --parent my-app`. Name it `<hub-id>-<topic>`.
- Any type can be a sub-page (project, decision, research, person…). Hubs have one level only: a sub-page cannot be a hub.
- The hub keeps the current state at the top and one line per sub-page; detail lives in the sub-pages.
- `context <hub>` lists the sub-pages with their summaries; `find "terms" --project <hub>` searches only that project.
- The index nests sub-pages under their hub; a hub with more than 15 sub-pages gets its own index in `indexes/hub-<id>.md`.
- When to split: the lint warns when a hub passes 400 words, any other page passes 500, or a "History" passes 15 entries (move older entries to `<hub-id>-history`).
- If a hub becomes obsolete, move its sub-pages to the new hub (the lint warns).

## Apply proposals from the local agent

1. Read `proposals.md`.
2. For each entry: check it against the sources, apply it to the page (or create the page, if it is `new`) and run `touch`.
3. Delete the entry from `proposals.md`. It is an inbox, not a history; the history lives in `log.md`.
4. `python3 scripts/wiki.py log update "applied proposals" --pages ...`

The lint warns when a proposal has been pending for more than 30 days.

## Ingest a source (document, notes, transcript)

1. Save the original in `raw/` with a kebab-case name (e.g. `raw/2026-12-12-kickoff-meeting.md`). It may stay in its original language.
2. Update existing pages and create only the missing ones, in English.
3. Add the path to `sources:` on every page that used the source.
4. `python3 scripts/wiki.py log ingest "source name" --pages id1,id2`

## Writing for a small model

- **`summary`** is what the model reads most: one sentence of up to 160 characters that says what the page contains, using the words someone would use to ask about it.
- **`aliases`**: other names for the subject (acronyms, Portuguese name, internal nickname). Search weighs them heavily.
- Put the most important information at the top of the page. `context` cuts long pages (about 6,000 characters).
- Short sentences, one idea per bullet, absolute dates (`YYYY-MM-DD`).
- Mark anything unconfirmed with "(unconfirmed)".

## Forbidden

- Passwords, tokens, API keys, certificates or any credential. The lint blocks the most common patterns.
- Sensitive personal data about anyone: health, personal finances, ID documents.
- Client source code or confidential data. Describe it without copying it.
- Hand-editing `index.md` or `indexes/`.
- Changing or deleting files in `raw/`.
- Deleting pages. Use `obsolete`.

## Commits

The local agent commits on a branch `agent/<YYYY-MM-DD>-<subject>`. The curator reviews, applies and merges into `main`.

## Frontmatter (required on every page)

```yaml
---
id: mobile-app            # same as the file name, kebab-case
type: project             # one of the types above
title: Mobile app
status: active            # active | paused | done | obsolete
summary: Expo app for caretakers; stack, deadlines and decisions.
aliases: [my-app, app de exemplo]
created: 2026-12-12
updated: 2026-12-12       # update with `wiki.py touch <id>`
tags: [react-native, expo]
sources: []               # paths in raw/ or URLs
related: []               # ids of related pages
parent:                   # hub id, only on sub-pages
superseded_by:            # only when status = obsolete
---
```
