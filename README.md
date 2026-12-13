# knowledge-base

> Public template of a personal knowledge base (Markdown + git, the "LLM Wiki" pattern). The content folders are empty: add your own pages with `scripts/wiki.py`.

Knowledge base about the projects I work on and what matters around them. It is plain Markdown versioned in git, maintained together with an AI agent following the "LLM Wiki" pattern, and Obsidian is used to read and edit it.

**Base language: English.** Every page, summary and log entry is written in English (see [`AGENTS.md`](AGENTS.md)).

- **Local agent rules (research):** [`AGENT_LOCAL.md`](AGENT_LOCAL.md), short on purpose
- **Curator rules (me or Claude Code):** [`AGENTS.md`](AGENTS.md) (`CLAUDE.md` just points to it)
- **Entry point:** [`index.md`](index.md), generated automatically
- **History:** [`log.md`](log.md), append only

## Setup (once)

Requires Python 3.9+ and nothing else.

```sh
cd ~/Dev/knowledge-base
git config core.hooksPath .githooks       # runs the lint before every commit
python3 scripts/wiki.py lint              # should report 0 error(s)
```

The workflow in `.github/workflows/lint.yml` runs the same lint on GitHub, so it also catches commits made with `--no-verify`.

## Obsidian

1. **Open folder as vault** and pick this folder.
2. Settings → Files & links:
   - *Use [[Wikilinks]]*: on
   - *New link format*: Shortest path when possible
   - *Excluded files*: `scripts`, `templates`, `.github`
3. Settings → Core plugins → **Templates**: on, with *Template folder location* = `templates`.

Prefer the `new` command (below) to create pages: it fills in everything and updates the index and log. If you create a page in Obsidian, create the file in the right folder with a kebab-case name (e.g. `wiki/projects/mobile-app.md`), insert the template for its type, fill in `summary` and run `python3 scripts/wiki.py index`.

## Day to day

```sh
# search (the local agent uses this instead of reading the whole index)
python3 scripts/wiki.py find "backend app"

# create
python3 scripts/wiki.py new project mobile-app "Mobile app" --summary "Expo app for ..." --aliases "app de exemplo" --tags expo,react-native

# the local agent suggests a change without editing the page
python3 scripts/wiki.py propose mobile-app "deadline changed" --text "New deadline: 2027-03-01" --source raw/2026-12-12-meeting.md

# after editing a page
python3 scripts/wiki.py touch mobile-app

# one page replaced another
python3 scripts/wiki.py obsolete old-stack --by new-stack

# record a change
python3 scripts/wiki.py log update "New app deadline" --pages mobile-app

# sources disagree: record it, then close it once decided
python3 scripts/wiki.py conflict mobile-app "MVP date: 2027-02-15 (kickoff) vs 2027-03-01 (client email)"
python3 scripts/wiki.py resolve mobile-app 1 "2027-03-01, confirmed by the owner"

# big project: a sub-page under a hub, and a search inside that project
python3 scripts/wiki.py new project mobile-app-auth "Mobile app: auth" --summary "..." --parent mobile-app
python3 scripts/wiki.py find "login" --project mobile-app

# validate everything
python3 scripts/wiki.py lint

# show a page with a summary of its linked pages (what the agent uses)
python3 scripts/wiki.py context mobile-app
```

## What the lint guarantees

**Errors (block the commit):**
- missing or invalid frontmatter, or empty required fields
- `id` different from the file name, or not kebab-case
- page in the wrong folder for its `type`
- invalid `status`, dates in the wrong format or in the future
- `[[...]]` links, `related`, `sources` or `superseded_by` pointing to something that does not exist
- `index.md` out of date
- `log.md` or `proposals.md` in the wrong format, or past log entries changed
- `parent` pointing to a missing page or to a sub-page (hubs have one level), or `## Conflicts` lines in the wrong format
- secret patterns: API keys, tokens, private keys, `password: ...`
- a file in `raw/` changed, renamed or deleted
- a page deleted (use `obsolete` instead)
- a page changed without updating its `updated` date

**Warnings:** conflict open for more than 14 days, hub over 400 words, History over 15 entries, sub-page of an obsolete hub, orphan page, not updated for more than 180 days, link to an obsolete page, duplicate titles or aliases, almost empty page or page over 500 words, long summary, proposal pending for more than 30 days, and a change with no log entry.

Use `lint --strict` to make warnings fail too.

**One-off migrations:** if a past log entry really has to change (like the move to English), commit with `WIKI_ALLOW_LOG_REWRITE=1 git commit ...`. Every other check still runs.

How conflicts and big projects are handled is described in [`AGENTS.md`](AGENTS.md).


## LLM review (now and then)

The lint does not catch contradictions in the content. Once a month, or every ~10 ingested sources, ask the curator agent:

> Read index.md and the active pages. List contradictions between pages, facts that are probably out of date, duplicate subjects that should be merged and missing pages. Do not change anything: only propose.

Then apply what you approve and record it with `wiki.py log lint "monthly review"`.

## Local model (Mac M2 Pro, 16 GB)

**Budget:** by default, macOS lets the GPU use about 2/3 of the memory of a 16 GB Mac (~10.7 GB). The system itself, Hermes, Obsidian and the browser share the same pool.

| Use | Model | Notes |
|---|---|---|
| Main | `qwen3.5:9b` | Uses ~7 to 8 GB. Ollama on Mac already runs it on the MLX runner |
| Short on memory or speed | `qwen3.5:4b` | Makes more mistakes on multi-step tasks |

```sh
ollama pull qwen3.5:9b
OLLAMA_CONTEXT_LENGTH=16384 ollama serve    # 16K context: enough for this base
```

**This machine's weak spot is reading the prompt.** The M2 Pro processes roughly 250 input tokens per second, so each 1,000 tokens of context cost ~4 s before the first word of the answer. That is why the base hands out little text at a time:
- a short `AGENT_LOCAL.md` to use as the agent's system prompt;
- `find` returns 5 results with summaries, instead of the agent reading the whole index;
- `context` cuts long pages and lists at most 10 linked pages;
- the lint warns when a page passes 500 words.

**Tools:** if Hermes allows it, expose only these commands to the model as tools: `find`, `context`, `new research`, `propose` and `lint`. Fewer tools means fewer wrong choices. Test tool calling before relying on it: Qwen 3.5 has had format problems on Ollama.

**Split of roles:** the local model reads, creates research pages and proposes changes in `proposals.md`. Editing, merging and applying proposals is up to me or a bigger model (Claude Code), following `AGENTS.md`.

If a remote model is ever used, the content of the pages it reads goes to that provider. No confidential client information here.
