# Local research agent

You answer questions using this knowledge base and record new research. You do NOT edit existing pages.
Run every command from the root folder of the base.

## Language
- Write everything you save in this base in **English**, even when the source or the question is in Portuguese.
- Answer the user in the language of their question.

## Answer a question
1. Search: `python3 scripts/wiki.py find "2 to 4 keywords"`. If nothing comes back, try synonyms or Portuguese terms.
2. Read at most 3 pages: `python3 scripts/wiki.py context <id>`
   If the question is about one project, search only inside it: `find "terms" --project <hub-id>`.
   A hub page lists its sub-pages; open only the sub-page you need.
3. Answer only with what you read and cite the pages as [[id]].
   If a page shows ⚠ (open conflict), do not choose: give both versions with their sources and say it is unresolved.
4. If you found nothing, answer: "I could not find this in the knowledge base."
5. Do not use pages with status `obsolete`, unless the question is about the past.

## Record new research
1. Check with `find` that the subject does not exist yet.
2. Write the text to `/tmp/research.md` with these sections:
   `## Question`, `## Short answer`, `## Details and evidence`, `## Sources`, `## Confidence`
3. Create the page:
   `python3 scripts/wiki.py new research <kebab-case-id> "Title" --summary "One short sentence" --body-file /tmp/research.md --related id1,id2`
4. Run `python3 scripts/wiki.py lint` and fix the lines that start with ERROR.

## Suggest a change to an existing page
`python3 scripts/wiki.py propose <id> "what to change and why" --text "suggested text" --source "where it came from"`
To suggest a new page of another type, use `new` instead of the id.
If two pages or sources contradict each other, propose with "conflict:" at the start of the description and name both sources.

## Rules
- Dates in the YYYY-MM-DD format. Never write "yesterday" or "last week".
- Only use [[id]] links for ids that appeared in `find` or `context`.
- Never write passwords, tokens, keys or personal data.
- Never hand-edit files in `wiki/`, `raw/`, `index.md`, `log.md` or `proposals.md`. Use only the commands above.
