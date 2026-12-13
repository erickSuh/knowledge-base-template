#!/usr/bin/env python3
"""wiki.py — knowledge base tool. Uses only the Python standard library.

Reading (local agent):
  find "terms" [--project ID] [--limit N] [--all]   search pages by relevance, with summary and snippet
  context ID                            show a page (size-capped), its sub-pages and linked pages

Writing:
  new TYPE ID "Title" --summary "..." [--parent HUB] [--aliases a,b] [--tags a,b] [--related x,y] [--body-file F|-]
  propose ID|new "what to change" [--text "..."|--text-file F|-] [--source S]
  touch ID [ID ...]                     set `updated` to today
  obsolete ID --by NEW_ID               mark a page as superseded
  log OP "description" [--pages a,b]    append an entry to log.md
  conflict ID "what disagrees"          record an unresolved conflict on a page
  resolve ID N "how it was resolved"    close conflict number N and note it in History

Maintenance:
  index [--check]                       generate (or check) index.md and indexes/
  lint [--staged] [--strict]            validate the whole base
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import signal
import subprocess
import sys
import unicodedata
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WIKI = ROOT / "wiki"
RAW = ROOT / "raw"
TEMPLATES = ROOT / "templates"
INDEX = ROOT / "index.md"
INDEXES = ROOT / "indexes"
LOG = ROOT / "log.md"
PROPOSALS = ROOT / "proposals.md"

TYPES = {  # type -> (folder, index section title)
    "project": ("projects", "Projects"),
    "organization": ("organizations", "Organizations"),
    "person": ("people", "People"),
    "decision": ("decisions", "Decisions"),
    "concept": ("concepts", "Concepts"),
    "tool": ("tools", "Tools"),
    "research": ("research", "Research"),
}
STATUSES = ["active", "paused", "done", "obsolete"]
REQUIRED = ["id", "type", "title", "status", "summary", "created", "updated"]
LIST_FIELDS = ["aliases", "tags", "sources", "related"]
LOG_OPS = ["create", "update", "ingest", "obsolete", "merge", "lint", "query"]
NO_ORPHAN_CHECK = {"project", "organization", "research"}  # roots and research may have no inbound links

# Limits sized for a ~9B model with a ~16K-token context (e.g. Mac M2 Pro 16 GB).
STALE_DAYS = 180
SUMMARY_MAX = 160          # characters per summary in the index
PAGE_WORDS_WARN = 500      # pages longer than this raise a warning
CONTEXT_MAX_CHARS = 6000   # ~1,500–2,000 tokens: `context` cuts the page here
CONTEXT_MAX_LINKS = 10     # linked pages listed by `context`
FIND_LIMIT = 5             # default number of `find` results
INDEX_TYPE_MAX = 40        # above this, a type gets its own index in indexes/
PROPOSAL_STALE_DAYS = 30
CONFLICT_STALE_DAYS = 14   # an open conflict older than this raises a warning
HUB_WORDS_WARN = 400       # hubs (pages with sub-pages) should stay shorter than other pages
HUB_INDEX_MAX = 15         # above this, a hub's sub-pages move to indexes/hub-<id>.md
CONTEXT_MAX_CHILDREN = 20  # sub-pages listed by `context`
HISTORY_MAX_ITEMS = 15     # longer History sections raise a warning
ALLOW_LOG_REWRITE = os.environ.get("WIKI_ALLOW_LOG_REWRITE") == "1"  # one-off migrations only

ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
LINK_RE = re.compile(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]")
LOG_HEAD_RE = re.compile(r"^## \[(\d{4}-\d{2}-\d{2})\] ([a-z]+) \| (.+)$")
PROP_HEAD_RE = re.compile(r"^## \[(\d{4}-\d{2}-\d{2})\] ([a-z0-9-]+) \| (.+)$")
CONFLICT_RE = re.compile(r"^- \[(\d{4}-\d{2}-\d{2})\] (.+)$")
CODE_RE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
TEXT_EXT = {".md", ".txt", ".csv", ".json", ".yaml", ".yml", ".html", ".xml", ".env"}
SECRET_PATTERNS = [
    ("Anthropic key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}")),
    ("OpenAI key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{20,}")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}")),
    ("AWS key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}")),
    ("Google key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}")),
    ("password/token in plain text", re.compile(
        r"(?i)\b(?:password|passwd|senha|secret|token|api[_-]?key)\b\s*[:=]\s*['\"]?"
        r"(?!\$|<|\{|os\.environ|process\.env|env\(|getenv)[^\s'\"<>]{6,}")),
]


def today() -> str:
    return dt.date.today().isoformat()


def norm(s: str) -> str:
    """Lowercase and strip accents, for search."""
    s = unicodedata.normalize("NFKD", s.lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def read_input(arg: str) -> str:
    if arg == "-":
        return sys.stdin.read()
    return Path(arg).read_text(encoding="utf-8")


# ---------------------------------------------------------------- frontmatter

def _clean(v: str) -> str:
    v = v.strip().strip("'\"").strip()
    m = re.fullmatch(r"\[\[([^\]|#]+)(?:#[^\]|]*)?(?:\|[^\]]*)?\]\]", v)  # "[[id]]" becomes "id"
    return m.group(1).strip() if m else v


def split_frontmatter(text: str):
    """Return (frontmatter lines, body) or (None, text)."""
    if not text.startswith("---\n"):
        return None, text
    lines = text.split("\n")
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return lines[1:i], "\n".join(lines[i + 1:])
    return None, text


def parse_frontmatter(lines: list[str]) -> tuple[dict, list[str]]:
    fm: dict = {}
    problems: list[str] = []
    key = None
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        item = re.match(r"^\s+-\s*(.*)$", line)
        if item and key is not None:  # block list (the format Obsidian writes)
            if not isinstance(fm.get(key), list):
                fm[key] = []
            val = _clean(item.group(1))
            if val:
                fm[key].append(val)
            continue
        if ":" not in line or line[0].isspace():
            problems.append(f"invalid frontmatter line: {line!r}")
            continue
        key, val = line.split(":", 1)
        key, val = key.strip(), val.strip()
        if val.startswith("[") and val.endswith("]") and not val.startswith("[["):
            inner = val[1:-1].strip()
            fm[key] = [_clean(x) for x in inner.split(",") if _clean(x)] if inner else []
        else:
            fm[key] = _clean(val)
    return fm, problems


class Page:
    def __init__(self, path: Path):
        self.path = path
        self.rel = path.relative_to(ROOT).as_posix()
        self.text = path.read_text(encoding="utf-8")
        fm_lines, self.body = split_frontmatter(self.text)
        self.has_fm = fm_lines is not None
        self.fm, self.fm_problems = parse_frontmatter(fm_lines) if self.has_fm else ({}, [])

    def get(self, key, default=""):
        v = self.fm.get(key, default)
        return ", ".join(v) if isinstance(v, list) else v

    def list(self, key) -> list[str]:
        v = self.fm.get(key, [])
        if isinstance(v, str):
            return [v] if v else []
        return v

    @property
    def id(self):
        return self.path.stem

    def body_links(self) -> list[str]:
        return [m.strip() for m in LINK_RE.findall(CODE_RE.sub("", self.body))]

    def out_links(self) -> set[str]:
        links = set(self.body_links()) | set(self.list("related"))
        if self.get("parent"):
            links.add(self.get("parent"))
        return links

    def section(self, title: str) -> list[str]:
        """Lines under '## title', up to the next '## ' heading."""
        out, inside = [], False
        for line in self.body.split("\n"):
            if line.startswith("## "):
                inside = line[3:].strip().lower() == title.lower()
                continue
            if inside:
                out.append(line)
        return out

    def conflicts(self) -> list[tuple[str, str]]:
        """Open conflicts as (date, text)."""
        return [(m.group(1), m.group(2)) for m in
                (CONFLICT_RE.match(l.strip()) for l in self.section("Conflicts")) if m]

    def bad_conflict_lines(self) -> list[str]:
        return [l for l in self.section("Conflicts") if l.strip() and not CONFLICT_RE.match(l.strip())]

    def words(self) -> int:
        return len(re.findall(r"\w+", self.body))


def load_pages() -> list[Page]:
    return [Page(p) for p in sorted(WIKI.rglob("*.md"))]


def set_field(path: Path, key: str, value: str) -> None:
    """Change one frontmatter field without touching the rest of the file."""
    text = path.read_text(encoding="utf-8")
    lines = text.split("\n")
    if not lines or lines[0] != "---":
        raise SystemExit(f"{path}: no frontmatter")
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        raise SystemExit(f"{path}: frontmatter is missing its closing '---'")
    new_line = f"{key}: {value}".rstrip()
    for i in range(1, end):
        if re.match(rf"^{re.escape(key)}\s*:", lines[i]):
            j = i + 1
            while j < end and re.match(r"^\s+-", lines[j]):  # drop block-list items
                j += 1
            lines[i:j] = [new_line]
            break
    else:
        lines.insert(end, new_line)
    path.write_text("\n".join(lines), encoding="utf-8")


def hub_children(pages: list[Page]) -> dict[str, list[Page]]:
    """{hub id: non-obsolete sub-pages}. Only one level: a page whose parent has a parent is not nested."""
    valid = {p.id: p for p in pages if p.has_fm}
    kids: dict[str, list[Page]] = defaultdict(list)
    for p in valid.values():
        par = p.get("parent")
        if (par and par != p.id and par in valid and not valid[par].get("parent")
                and p.get("status") != "obsolete" and valid[par].get("status") != "obsolete"):
            kids[par].append(p)
    for k in kids.values():
        k.sort(key=lambda p: p.get("title").lower())
    return kids


def edit_body(path: Path, fn) -> None:
    """Rewrite the body lines of a page with fn(lines) -> lines, keeping the frontmatter."""
    text = path.read_text(encoding="utf-8")
    fm_lines, body = split_frontmatter(text)
    if fm_lines is None:
        raise SystemExit(f"{path}: no frontmatter")
    head = "---\n" + "\n".join(fm_lines) + "\n---\n"
    path.write_text(head + "\n".join(fn(body.split("\n"))), encoding="utf-8")


def section_bounds(lines: list[str], title: str):
    """(start, end) line indexes of the content under '## title', or None."""
    for i, l in enumerate(lines):
        if l.startswith("## ") and l[3:].strip().lower() == title.lower():
            j = i + 1
            while j < len(lines) and not lines[j].startswith("## "):
                j += 1
            return i + 1, j
    return None


def add_bullet(lines: list[str], title: str, bullet: str, before: str | None = None) -> list[str]:
    b = section_bounds(lines, title)
    if b:
        start, end = b
        k = end
        while k > start and not lines[k - 1].strip():
            k -= 1
        return lines[:k] + [bullet] + lines[k:]
    block = [f"## {title}", bullet, ""]
    if before and section_bounds(lines, before):
        i = section_bounds(lines, before)[0] - 1
        return lines[:i] + block + lines[i:]
    while lines and not lines[-1].strip():
        lines = lines[:-1]
    return lines + [""] + block


def csv_list(s: str) -> list[str]:
    return [x.strip() for x in (s or "").split(",") if x.strip()]


# ---------------------------------------------------------------- index

GEN_NOTE = "> Generated by `python3 scripts/wiki.py index`. Do not edit by hand."


def render_indexes(pages: list[Page]) -> dict[Path, str]:
    """Return {file: content} for index.md and, when needed, indexes/<folder>.md."""
    valid = [p for p in pages if p.has_fm and p.get("type") in TYPES]
    files: dict[Path, str] = {}
    out = [
        "# Index",
        "",
        GEN_NOTE,
        "> Agent: read this file first, or use `python3 scripts/wiki.py find \"terms\"`.",
        "",
    ]
    if not valid:
        out += ["_No pages yet._", ""]
    order = {s: i for i, s in enumerate(STATUSES)}

    def section(label: str, folder: str, entries: list[str], note: str = "") -> None:
        if len(entries) > INDEX_TYPE_MAX:
            files[INDEXES / f"{folder}.md"] = "\n".join(
                [f"# Index: {label}", "", GEN_NOTE, ""] + ([note, ""] if note else []) + entries + [""])
            out.extend([f"## {label}", "",
                        f"{len(entries)} pages: see [[indexes/{folder}]] or use `wiki.py find`.", ""])
        else:
            out.extend([f"## {label}", ""] + ([note, ""] if note else []) + entries + [""])

    kids = hub_children(valid)
    nested = {c.id for cs in kids.values() for c in cs}

    def entry(p: Page, indent: str = "") -> str:
        flag = " · ⚠ conflict" if p.conflicts() else ""
        return f"{indent}- [[{p.id}]] — {p.get('summary')} · `{p.get('status')}` · {p.get('updated')}{flag}"

    for t, (folder, label) in TYPES.items():
        group = [p for p in valid if p.get("type") == t and p.get("status") != "obsolete" and p.id not in nested]
        if group:
            group.sort(key=lambda p: (order.get(p.get("status"), 9), p.get("title").lower()))
            entries = []
            for p in group:
                entries.append(entry(p))
                children = kids.get(p.id, [])
                if len(children) > HUB_INDEX_MAX:
                    files[INDEXES / f"hub-{p.id}.md"] = "\n".join(
                        [f"# Index: {p.get('title')} (sub-pages of [[{p.id}]])", "", GEN_NOTE, ""]
                        + [entry(c) for c in children] + [""])
                    entries.append(f"  - {len(children)} sub-pages: see [[indexes/hub-{p.id}]] "
                                   f"or use `wiki.py find \"terms\" --project {p.id}`")
                else:
                    entries.extend(entry(c, "  ") for c in children)
            section(label, folder, entries)
    obsolete = sorted((p for p in valid if p.get("status") == "obsolete"), key=lambda p: p.id)
    if obsolete:
        entries = []
        for p in obsolete:
            by = p.get("superseded_by")
            entries.append(f"- [[{p.id}]] — {p.get('summary')}" + (f" → superseded by [[{by}]]" if by else ""))
        section("Obsolete", "obsolete", entries,
                "> Do not use these to answer, unless the question is about the past.")
    files[INDEX] = "\n".join(out)
    return files


def indexes_in_sync(pages: list[Page]) -> bool:
    want = render_indexes(pages)
    for f, content in want.items():
        if not f.exists() or f.read_text(encoding="utf-8") != content:
            return False
    extra = [f for f in INDEXES.glob("*.md")] if INDEXES.exists() else []
    return all(f in want for f in extra)


def write_index(pages=None) -> None:
    want = render_indexes(pages if pages is not None else load_pages())
    for f, content in want.items():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content, encoding="utf-8")
    if INDEXES.exists():
        for f in INDEXES.glob("*.md"):
            if f not in want:
                f.unlink()


# ---------------------------------------------------------------- log

def append_log(op: str, desc: str, pages: list[str] | None = None) -> None:
    if op not in LOG_OPS:
        raise SystemExit(f"invalid operation: {op}. Use one of: {', '.join(LOG_OPS)}")
    desc = " ".join(desc.split())
    text = LOG.read_text(encoding="utf-8") if LOG.exists() else "# Log\n"
    if not text.endswith("\n"):
        text += "\n"
    text += f"\n## [{today()}] {op} | {desc}\n"
    if pages:
        text += "- pages: " + ", ".join(f"[[{p}]]" for p in pages) + "\n"
    LOG.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------- lint

def git(*args) -> str:
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def file_exists_in_repo(target: str) -> bool:
    """Accept a path from the root (raw/x.pdf, indexes/projects) or just a file name in raw/."""
    if (ROOT / target).exists() or (ROOT / f"{target}.md").exists():
        return True
    return any(p.name == target or p.stem == target for p in RAW.rglob("*") if p.is_file())


def lint(staged: bool = False) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warns: list[str] = []
    pages = load_pages()
    by_id: dict[str, Page] = {}
    t = dt.date.today()
    hubs = hub_children(pages)

    for p in pages:
        E = lambda m, p=p: errors.append(f"{p.rel}: {m}")
        W = lambda m, p=p: warns.append(f"{p.rel}: {m}")
        if p.id in by_id:
            E(f"duplicate id (also in {by_id[p.id].rel})")
        by_id.setdefault(p.id, p)
        if not p.has_fm:
            E("no frontmatter (the file must start with '---')")
            continue
        for prob in p.fm_problems:
            E(prob)
        for k in REQUIRED:
            if not str(p.get(k)).strip():
                E(f"required field empty or missing: {k}")
        if re.search(r"\{\{(?:title|date)[^}]*\}\}", p.text):
            E("still has template placeholders ({{...}})")
        if not ID_RE.match(p.id):
            E("file name must be kebab-case: lowercase letters, digits and hyphens")
        if p.get("id") and p.get("id") != p.id:
            E(f"id '{p.get('id')}' differs from the file name '{p.id}'")
        typ = p.get("type")
        if typ and typ not in TYPES:
            E(f"invalid type '{typ}'. Use: {', '.join(TYPES)}")
        elif typ and p.path.parent != WIKI / TYPES[typ][0]:
            E(f"type '{typ}' must live in wiki/{TYPES[typ][0]}/")
        st = p.get("status")
        if st and st not in STATUSES:
            E(f"invalid status '{st}'. Use: {', '.join(STATUSES)}")
        dates = {}
        for k in ("created", "updated"):
            v = p.get(k)
            if v and not DATE_RE.match(v):
                E(f"{k} must use the YYYY-MM-DD format")
            elif v:
                try:
                    dates[k] = dt.date.fromisoformat(v)
                except ValueError:
                    E(f"{k} is not a valid date")
        if "updated" in dates and dates["updated"] > t:
            E("updated is in the future")
        if len(dates) == 2 and dates["updated"] < dates["created"]:
            E("updated is earlier than created")
        if st == "active" and "updated" in dates and (t - dates["updated"]).days > STALE_DAYS:
            W(f"not updated for more than {STALE_DAYS} days: review it or change its status")
        summary = p.get("summary")
        if len(summary) > SUMMARY_MAX:
            W(f"summary has {len(summary)} characters (recommended maximum: {SUMMARY_MAX})")
        if "[[" in summary:
            E("summary must be one line of plain text, without links")
        for k in LIST_FIELDS:
            if k in p.fm and not isinstance(p.fm[k], list) and p.fm[k]:
                W(f"{k} should be a list, e.g. {k}: [a, b]")
        if not p.body.strip() or len(re.sub(r"[#\s\-]", "", p.body)) < 40:
            W("page is almost empty")
        limit = HUB_WORDS_WARN if p.id in hubs else PAGE_WORDS_WARN
        if p.words() > limit:
            W(f"page has {p.words()} words (recommended: up to {limit}"
              + (" for a hub" if p.id in hubs else "") + "). Move detail into sub-pages")
        history = [l for l in p.section("History") if l.strip().startswith("- ")]
        if len(history) > HISTORY_MAX_ITEMS:
            W(f"History has {len(history)} entries (recommended: up to {HISTORY_MAX_ITEMS}). "
              f"Move older ones to a sub-page {p.id}-history")
        for l in p.bad_conflict_lines():
            E(f"conflict entries must look like '- [YYYY-MM-DD] what disagrees': {l.strip()[:60]}")
        for d, txt in p.conflicts():
            try:
                age = (t - dt.date.fromisoformat(d)).days
            except ValueError:
                E(f"conflict has an invalid date: {d}")
                continue
            if age > CONFLICT_STALE_DAYS:
                W(f"conflict open since {d} ({txt[:50]}…): resolve it with wiki.py resolve {p.id} N \"...\"")

    ids = set(by_id)
    inbound: dict[str, set[str]] = {i: set() for i in ids}
    titles: dict[str, str] = {}
    alias_owner: dict[str, str] = {}
    for p in pages:
        if not p.has_fm:
            continue
        E = lambda m, p=p: errors.append(f"{p.rel}: {m}")
        W = lambda m, p=p: warns.append(f"{p.rel}: {m}")
        tl = p.get("title").strip().lower()
        if tl and tl in titles:
            W(f"same title as {titles[tl]}: duplicate subject? Consider merging")
        titles.setdefault(tl, p.rel)
        if p.get("status") != "obsolete":
            for al in p.list("aliases"):
                k = norm(al)
                if k in alias_owner and alias_owner[k] != p.id:
                    W(f"alias '{al}' is also used in [[{alias_owner[k]}]]")
                alias_owner.setdefault(k, p.id)
        for target in p.body_links():
            if target in ids:
                if target != p.id:
                    inbound[target].add(p.id)
                if p.get("status") != "obsolete" and by_id[target].get("status") == "obsolete":
                    by = by_id[target].get("superseded_by")
                    W(f"links to obsolete page [[{target}]]" + (f": replace with [[{by}]]" if by else ""))
            elif not file_exists_in_repo(target):
                E(f"broken link [[{target}]]")
        for r in p.list("related"):
            if r not in ids:
                E(f"related points to a missing id: {r}")
            elif r != p.id:
                inbound[r].add(p.id)
        for s in p.list("sources"):
            if not re.match(r"^https?://", s) and not (ROOT / s).exists():
                E(f"source not found: {s} (use a path in raw/ or a URL)")
        par = p.get("parent")
        if par:
            if par == p.id:
                E("parent points to the page itself")
            elif par not in ids:
                E(f"parent points to a missing id: {par}")
            else:
                inbound[par].add(p.id)
                inbound[p.id].add(par)
                if by_id[par].get("parent"):
                    E(f"parent [[{par}]] is itself a sub-page: hubs have only one level")
                if by_id[par].get("status") == "obsolete" and p.get("status") != "obsolete":
                    W(f"parent [[{par}]] is obsolete: move this page to the new hub")
        st, by = p.get("status"), p.get("superseded_by")
        if st == "obsolete" and not by:
            W("obsolete page without superseded_by")
        if by and st != "obsolete":
            E("superseded_by is set, but status is not 'obsolete'")
        if by and by not in ids:
            E(f"superseded_by points to a missing id: {by}")
        if by == p.id:
            E("superseded_by points to the page itself")

    for p in pages:
        if (p.has_fm and p.get("type") not in NO_ORPHAN_CHECK and p.get("status") != "obsolete"
                and p.id in inbound and not inbound[p.id]):
            warns.append(f"{p.rel}: orphan page (no other page links to it)")

    # indexes
    if not indexes_in_sync(pages):
        errors.append("index.md: out of date. Run: python3 scripts/wiki.py index")

    # log
    if not LOG.exists():
        errors.append("log.md: file does not exist")
    else:
        last = None
        for n, line in enumerate(LOG.read_text(encoding="utf-8").splitlines(), 1):
            if not line.startswith("## "):
                continue
            m = LOG_HEAD_RE.match(line)
            if not m:
                errors.append(f"log.md:{n}: heading does not match '## [YYYY-MM-DD] operation | description'")
                continue
            d, op = m.group(1), m.group(2)
            if op not in LOG_OPS:
                errors.append(f"log.md:{n}: invalid operation '{op}'. Use: {', '.join(LOG_OPS)}")
            if d > today():
                errors.append(f"log.md:{n}: date is in the future")
            if last and d < last:
                warns.append(f"log.md:{n}: out of chronological order (only append entries at the end)")
            last = max(last or d, d)

    # proposals
    if PROPOSALS.exists():
        for n, line in enumerate(PROPOSALS.read_text(encoding="utf-8").splitlines(), 1):
            if not line.startswith("## "):
                continue
            m = PROP_HEAD_RE.match(line)
            if not m:
                errors.append(f"proposals.md:{n}: heading does not match '## [YYYY-MM-DD] id | description'")
                continue
            d, target = m.group(1), m.group(2)
            if target != "new" and target not in ids:
                warns.append(f"proposals.md:{n}: proposal for a missing page: {target}")
            try:
                if (t - dt.date.fromisoformat(d)).days > PROPOSAL_STALE_DAYS:
                    warns.append(f"proposals.md:{n}: proposal pending for more than {PROPOSAL_STALE_DAYS} days")
            except ValueError:
                errors.append(f"proposals.md:{n}: invalid date")

    # secrets
    scan = [INDEX, LOG, PROPOSALS] + [f for d in (WIKI, RAW) for f in d.rglob("*")
                                      if f.is_file() and f.suffix.lower() in TEXT_EXT]
    for f in scan:
        if not f.exists():
            continue
        for n, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            for name, rx in SECRET_PATTERNS:
                if rx.search(line):
                    errors.append(f"{f.relative_to(ROOT).as_posix()}:{n}: looks like a {name}. Remove it before committing")
                    break

    # rules that depend on what is being committed
    if staged:
        status = git("diff", "--cached", "--name-status", "-M")
        touched_wiki = False
        log_staged = False
        for line in status.splitlines():
            parts = line.split("\t")
            code, paths = parts[0], parts[1:]
            for path in paths:
                if path.startswith("raw/") and not path.endswith(".gitkeep") and code[0] in "MDR":
                    errors.append(f"{path}: files in raw/ are immutable (do not change, rename or delete them)")
                if path.startswith("wiki/") and path.endswith(".md"):
                    touched_wiki = True
                    if code[0] == "D":
                        errors.append(f"{path}: do not delete pages. Use: wiki.py obsolete <id> --by <new-id>")
                    if code[0] == "M":
                        f = ROOT / path
                        if f.exists():
                            pg = Page(f)
                            if pg.get("updated") != today():
                                errors.append(f"{path}: page changed without updating its date. Run: python3 scripts/wiki.py touch {pg.id}")
                if path == "log.md":
                    log_staged = True
                    if code[0] == "M" and not ALLOW_LOG_REWRITE:
                        old = git("show", "HEAD:log.md")
                        new = LOG.read_text(encoding="utf-8")
                        if old and not new.startswith(old.rstrip("\n")):
                            errors.append("log.md: past entries were changed (the log only accepts entries appended at the end)")
        if touched_wiki and not log_staged:
            warns.append("pages changed without a log.md entry. Run: python3 scripts/wiki.py log ...")

    return errors, warns


# ---------------------------------------------------------------- commands

def find_page(pid: str) -> Page:
    for p in load_pages():
        if p.id == pid:
            return p
    raise SystemExit(f"page not found: {pid}. Use: python3 scripts/wiki.py find \"terms\"")


def cmd_new(a) -> None:
    if a.type not in TYPES:
        raise SystemExit(f"invalid type. Use: {', '.join(TYPES)}")
    if not ID_RE.match(a.id):
        raise SystemExit("id must be kebab-case: lowercase letters, digits and hyphens (e.g. mobile-app)")
    pages = load_pages()
    if any(p.id == a.id for p in pages):
        raise SystemExit(f"a page with id '{a.id}' already exists. Do not create another: suggest the change with `propose`")
    ids = {p.id for p in pages}
    missing = [r for r in csv_list(a.related) if r not in ids]
    if missing:
        raise SystemExit(f"--related has missing ids: {', '.join(missing)}")
    if a.parent:
        hub = next((p for p in pages if p.id == a.parent), None)
        if hub is None:
            raise SystemExit(f"--parent: page not found: {a.parent}")
        if hub.get("parent"):
            raise SystemExit(f"--parent: [[{a.parent}]] is itself a sub-page; use its hub [[{hub.get('parent')}]]")
    summary = " ".join(a.summary.split())
    if not summary:
        raise SystemExit("--summary cannot be empty")
    tpl = (TEMPLATES / f"{a.type}.md").read_text(encoding="utf-8")
    _, body = split_frontmatter(tpl)
    if a.body_file:
        content = read_input(a.body_file).strip()
        content = re.sub(r"\A---\n.*?\n---\n", "", content, flags=re.S).strip()  # ignore pasted frontmatter
        content = re.sub(r"\A# .*\n+", "", content)  # the script adds the title
        body = f"\n# {a.title}\n\n{content}\n"
    body = body.replace("{{title}}", a.title).replace("{{date:YYYY-MM-DD}}", today())
    values = {
        "id": a.id, "type": a.type, "title": a.title, "status": "active", "summary": summary,
        "aliases": "[" + ", ".join(csv_list(a.aliases)) + "]",
        "created": today(), "updated": today(),
        "tags": "[" + ", ".join(csv_list(a.tags)) + "]",
        "sources": "[" + ", ".join(csv_list(a.sources)) + "]",
        "related": "[" + ", ".join(csv_list(a.related)) + "]",
        "parent": a.parent,
        "superseded_by": "",
    }
    fm = "\n".join(f"{k}: {v}".rstrip() for k, v in values.items())
    path = WIKI / TYPES[a.type][0] / f"{a.id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{fm}\n---\n{body}", encoding="utf-8")
    write_index()
    if not a.no_log:
        append_log("create", a.title, [a.id])
    print(path.relative_to(ROOT).as_posix())


def cmd_propose(a) -> None:
    target = a.id
    if target != "new":
        find_page(target)  # fails if the page does not exist
    desc = " ".join(a.desc.split())
    if not desc:
        raise SystemExit("describe the change")
    text = a.text or (read_input(a.text_file) if a.text_file else "")
    out = PROPOSALS.read_text(encoding="utf-8") if PROPOSALS.exists() else (
        "# Proposals\n\n"
        "> Suggestions from the local agent. The curator reviews them, applies them to the page and deletes the entry.\n"
        "> Add entries with `python3 scripts/wiki.py propose ...`.\n")
    if not out.endswith("\n"):
        out += "\n"
    out += f"\n## [{today()}] {target} | {desc}\n"
    if text.strip():
        out += "\n" + text.strip() + "\n"
    if a.source:
        out += f"\n- source: {a.source}\n"
    PROPOSALS.write_text(out, encoding="utf-8")
    print(f"proposal saved in proposals.md for: {target}")


def cmd_conflict(a) -> None:
    p = find_page(a.id)
    desc = " ".join(a.desc.split())
    if not desc:
        raise SystemExit("describe what disagrees, with both versions and their sources")
    edit_body(p.path, lambda lines: add_bullet(lines, "Conflicts", f"- [{today()}] {desc}", before="History"))
    set_field(p.path, "updated", today())
    write_index()
    if not a.no_log:
        append_log("update", f"Conflict recorded on {p.get('title')}: {desc}", [p.id])
    print(f"conflict recorded on {p.id}")


def cmd_resolve(a) -> None:
    p = find_page(a.id)
    open_ = p.conflicts()
    if not 1 <= a.n <= len(open_):
        listing = "\n".join(f"  {i}. [{d}] {t}" for i, (d, t) in enumerate(open_, 1)) or "  (none)"
        raise SystemExit(f"{p.id} has no conflict number {a.n}. Open conflicts:\n{listing}")
    d, txt = open_[a.n - 1]
    how = " ".join(a.how.split())
    if not how:
        raise SystemExit("say how it was resolved")

    def fn(lines):
        start, end = section_bounds(lines, "Conflicts")
        seen, out = 0, list(lines)
        for i in range(start, end):
            if CONFLICT_RE.match(out[i].strip()):
                seen += 1
                if seen == a.n:
                    del out[i]
                    break
        start, end = section_bounds(out, "Conflicts")
        if not any(l.strip() for l in out[start:end]):  # drop the empty section
            del out[start - 1:end]
        return add_bullet(out, "History", f"- {today()}: resolved conflict from {d} ({txt}) → {how}")

    edit_body(p.path, fn)
    set_field(p.path, "updated", today())
    write_index()
    if not a.no_log:
        append_log("update", f"Conflict resolved on {p.get('title')}: {how}", [p.id])
    print(f"conflict {a.n} resolved on {p.id}")


def cmd_touch(a) -> None:
    for pid in a.ids:
        set_field(find_page(pid).path, "updated", today())
    write_index()
    print(f"updated = {today()}: {', '.join(a.ids)}")


def cmd_obsolete(a) -> None:
    old, new = find_page(a.id), find_page(a.by)
    if old.id == new.id:
        raise SystemExit("--by must be a different page")
    set_field(old.path, "status", "obsolete")
    set_field(old.path, "superseded_by", new.id)
    set_field(old.path, "updated", today())
    write_index()
    if not a.no_log:
        append_log("obsolete", f"{old.get('title')} superseded by {new.get('title')}", [old.id, new.id])
    print(f"{old.id} → obsolete, superseded by {new.id}")


def cmd_index(a) -> None:
    pages = load_pages()
    if a.check:
        ok = indexes_in_sync(pages)
        print("index.md is up to date" if ok else "index.md is out of date")
        sys.exit(0 if ok else 1)
    write_index(pages)
    print("index.md generated")


def cmd_log(a) -> None:
    append_log(a.op, a.desc, csv_list(a.pages) or None)
    print("entry appended to log.md")


def cmd_lint(a) -> None:
    errors, warns = lint(staged=a.staged)
    for w in warns:
        print(f"WARNING  {w}")
    for e in errors:
        print(f"ERROR    {e}")
    failed = bool(errors) or (a.strict and bool(warns))
    print(f"\n{len(errors)} error(s), {len(warns)} warning(s)" + (" — fix before committing" if failed else " — ok"))
    sys.exit(1 if failed else 0)


def cmd_find(a) -> None:
    terms = [norm(x) for x in re.findall(r"\w+", a.query) if len(x) > 1]
    if not terms:
        raise SystemExit("give at least one term with 2+ letters")
    results = []
    for p in load_pages():
        if not p.has_fm:
            continue
        if a.project and p.id != a.project and p.get("parent") != a.project:
            continue
        head = norm(" ".join([p.id.replace("-", " "), p.get("title"), " ".join(p.list("aliases"))]))
        tags = norm(" ".join(p.list("tags")))
        summ = norm(p.get("summary"))
        body = norm(p.body)
        score, hits = 0.0, 0
        for term in terms:
            s = 5 * (term in head) + 3 * (term in tags) + 3 * (term in summ) + min(body.count(term), 5)
            score += s
            hits += s > 0
        if not score:
            continue
        score *= hits / len(terms)  # favor pages that contain every term
        if p.get("status") == "obsolete" and not a.all:
            score *= 0.2
        results.append((score, p))
    results.sort(key=lambda r: (-r[0], r[1].id))
    if not results:
        print("no pages found. Try synonyms, fewer words, or Portuguese/English variants.")
        return
    for score, p in results[: a.limit]:
        flags = (f" · part of [[{p.get('parent')}]]" if p.get("parent") else "") + \
                (f" · ⚠ {len(p.conflicts())} open conflict(s)" if p.conflicts() else "")
        print(f"[[{p.id}]] ({p.get('type')}, {p.get('status')}) — {p.get('summary')}{flags}")
        for line in p.body.splitlines():  # a snippet with the first matching term
            ln = norm(line)
            if line.strip() and not line.startswith("#") and any(t in ln for t in terms):
                snippet = " ".join(line.split())
                print(f"    … {snippet[:160]}{'…' if len(snippet) > 160 else ''}")
                break
    if len(results) > a.limit:
        print(f"(+{len(results) - a.limit} more results; refine the terms or use --limit)")


def cmd_context(a) -> None:
    pages = {p.id: p for p in load_pages()}
    p = pages.get(a.id) or find_page(a.id)
    if p.conflicts():
        print(f"⚠ This page has {len(p.conflicts())} open conflict(s) (see '## Conflicts'). "
              "Do not pick a side: report both versions and their sources.\n")
    text = p.text.rstrip()
    if len(text) > CONTEXT_MAX_CHARS:
        cut = text.rfind("\n", 0, CONTEXT_MAX_CHARS)
        cut = cut if cut > CONTEXT_MAX_CHARS // 2 else CONTEXT_MAX_CHARS
        print(text[:cut])
        print(f"\n[… page truncated: {len(text) - cut} characters left. Read {p.rel} only if you need the rest.]")
    else:
        print(text)

    def line(i):
        q = pages[i]
        flag = " · ⚠ conflict" if q.conflicts() else ""
        return f"- [[{i}]] ({q.get('type')}, {q.get('status')}) — {q.get('summary')}{flag}"

    par = p.get("parent")
    children = hub_children(list(pages.values())).get(p.id, [])
    if par and par in pages:
        print("\n---\n## Part of")
        print(line(par))
    if children:
        print(f"\n---\n## Sub-pages ({len(children)})")
        print("\n".join(line(c.id) for c in children[:CONTEXT_MAX_CHILDREN]))
        if len(children) > CONTEXT_MAX_CHILDREN:
            print(f"(+{len(children) - CONTEXT_MAX_CHILDREN} more: use `wiki.py find \"terms\" --project {p.id}`)")
    skip = {p.id, par} | {c.id for c in children}
    links_out = sorted(x for x in p.out_links() if x in pages and x not in skip)
    links_in = sorted(q.id for q in pages.values() if p.id in q.out_links() and q.id not in skip and q.id not in links_out)
    linked = [("This page links to:", links_out), ("Pages linking here:", links_in)]
    print("\n---\n## Linked pages")
    shown = 0
    for label, ids in linked:
        ids = ids[: max(0, CONTEXT_MAX_LINKS - shown)]
        if ids:
            print(label)
            print("\n".join(line(i) for i in ids))
            shown += len(ids)
    total = len(links_out) + len(links_in)
    if not total:
        print("(none)")
    elif total > shown:
        print(f"(+{total - shown} linked pages not listed)")
    if p.get("superseded_by"):
        print(f"\nWARNING: obsolete page. Use [[{p.get('superseded_by')}]].")


def main() -> None:
    if hasattr(signal, "SIGPIPE"):
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)  # quiet exit when piped to head
    ap = argparse.ArgumentParser(description="Knowledge base tool.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("find", help="search pages by relevance")
    s.add_argument("query")
    s.add_argument("--limit", type=int, default=FIND_LIMIT)
    s.add_argument("--all", action="store_true", help="do not down-rank obsolete pages")
    s.add_argument("--project", default="", help="only the hub with this id and its sub-pages")
    s.set_defaults(fn=cmd_find)

    s = sub.add_parser("context", help="show a page and a summary of its linked pages")
    s.add_argument("id")
    s.set_defaults(fn=cmd_context)

    s = sub.add_parser("new", help="create a page from its template")
    s.add_argument("type", choices=list(TYPES))
    s.add_argument("id")
    s.add_argument("title")
    s.add_argument("--summary", required=True)
    s.add_argument("--aliases", default="")
    s.add_argument("--tags", default="")
    s.add_argument("--sources", default="")
    s.add_argument("--related", default="")
    s.add_argument("--parent", default="", help="id of the hub page this page belongs to")
    s.add_argument("--body-file", default="", help="file with the page body ('-' reads standard input)")
    s.add_argument("--no-log", action="store_true")
    s.set_defaults(fn=cmd_new)

    s = sub.add_parser("propose", help="suggest a change without editing the page")
    s.add_argument("id", help="page id, or 'new' to suggest a new page")
    s.add_argument("desc")
    s.add_argument("--text", default="")
    s.add_argument("--text-file", default="", help="file with the suggested text ('-' reads standard input)")
    s.add_argument("--source", default="")
    s.set_defaults(fn=cmd_propose)

    s = sub.add_parser("conflict", help="record an unresolved conflict on a page")
    s.add_argument("id")
    s.add_argument("desc", help='e.g. "backend: Supabase (raw/a.md) vs Firebase (raw/b.md)"')
    s.add_argument("--no-log", action="store_true")
    s.set_defaults(fn=cmd_conflict)

    s = sub.add_parser("resolve", help="close an open conflict and note the outcome in History")
    s.add_argument("id")
    s.add_argument("n", type=int, help="conflict number, as listed by `context` (1 = first)")
    s.add_argument("how")
    s.add_argument("--no-log", action="store_true")
    s.set_defaults(fn=cmd_resolve)

    s = sub.add_parser("touch", help="set the 'updated' date to today")
    s.add_argument("ids", nargs="+")
    s.set_defaults(fn=cmd_touch)

    s = sub.add_parser("obsolete", help="mark a page as superseded by another")
    s.add_argument("id")
    s.add_argument("--by", required=True)
    s.add_argument("--no-log", action="store_true")
    s.set_defaults(fn=cmd_obsolete)

    s = sub.add_parser("index", help="generate index.md")
    s.add_argument("--check", action="store_true")
    s.set_defaults(fn=cmd_index)

    s = sub.add_parser("log", help="append an entry to log.md")
    s.add_argument("op", choices=LOG_OPS)
    s.add_argument("desc")
    s.add_argument("--pages", default="")
    s.set_defaults(fn=cmd_log)

    s = sub.add_parser("lint", help="validate the base")
    s.add_argument("--staged", action="store_true", help="also validate what is staged in git")
    s.add_argument("--strict", action="store_true", help="warnings also fail")
    s.set_defaults(fn=cmd_lint)

    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
