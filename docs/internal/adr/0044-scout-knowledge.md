# ADR 0044: Scout Knowledge for Chat and Coding Agents

**Date:** 2026-11
**Status:** Proposed
**Decision Owner:** TAG Team

## Context

Everything Scout chat knows lives in one system prompt, `helm/open-webui-bootstrap/files/payloads/scout-system-prompt.md`: rules for every query, the full table and column reference, SQL patterns, tool instructions, charting guidance and domain notes such as the LI-RADS regexes. It was inlined because native function calling skips Open WebUI's RAG injection, so knowledge collections never reach the model. Each new topic makes it longer.

Chat is also no longer the only client. Notebook pods now work with Claude Code and Codex, and they know nothing about Scout. A PHI-approved Claude desktop app may come later and would need the same knowledge.

Most of this knowledge is site-specific. The `reports` tables, the `_epic_view` family and the domain notes may not be needed at other sites. Another site could build its own importer and get different tables.

All of these clients (OWUI, Claude Code, and Codex) now read the same skill format: a folder with a `SKILL.md` (a name and a one-line description in frontmatter, then instructions) and optional reference files. Open WebUI 0.13, Claude Code, Codex and Claude org skills all load it, and all of them list only the name and description up front and load the rest when a question matches.

## Decision

### Knowledge is markdown in one directory

```
scout-knowledge/
  core.md          rules for every query, table reference, SQL patterns, examples
  owui-tools.md    how to use the Open WebUI tools (find_reports, query_sql, charts)
  notebook.md      how to query from a notebook (scout.query(), DESCRIBE)
  skills/
    scout-liver-lirads/SKILL.md, references/
    scout-longitudinal-queries/SKILL.md, references/
    ...
```

`core.md` is always loaded into OWUI, CC and Codex. Topic knowledge goes in a skill, one skill per topic, named `scout-<topic>`. The model loads a skill when the question matches its description.

The directory sits at the top of the repo, `scout-knowledge/`, not inside any chart, as it is now shared by multiple services.

### One ConfigMap feeds in-cluster clients

Ansible builds a ConfigMap, `scout-knowledge`, from the directory. Open WebUI and JupyterHub both run in `scout-analytics` by default, so one ConfigMap serves both. If a site puts them in different namespaces, ansible creates the same ConfigMap in each.

- The Open WebUI bootstrap Job mounts it and pushes the system prompt and skills through the Open WebUI API.
- Notebook pods mount it read-only at the paths Claude Code and Codex read.

### Each client gets the same files

| Client | Always loaded | Skills | How it gets there |
|---|---|---|---|
| Open WebUI (chat) | System prompt: `core.md` + `owui-tools.md` | Open WebUI skills | The bootstrap Job reads the ConfigMap and pushes them on every run |
| Claude Code (notebooks) | `/etc/claude-code/CLAUDE.md`: `core.md` + `notebook.md` | `/etc/claude-code/.claude/skills/` | Mounted from the ConfigMap |
| Codex (notebooks) | See below | `/etc/codex/skills/` | Mounted from the ConfigMap |

Codex reads skills from `/etc/codex/skills`, but it has no admin location for `AGENTS.md`; it reads only `$CODEX_HOME/AGENTS.md`. The candidates are `developer_instructions` in `/etc/codex/config.toml` (a default users can override) or a link from `~/.codex/AGENTS.md` made at pod start. Starter files are not an option, since they are copied once and never updated. This is settled when the notebook side is built.

Everything under `/etc` is a read-only mount, so updates reach every user on their next pod start. Users can still add their own skills and `CLAUDE.md` in their home directory.

Agents outside the cluster, such as a Claude desktop app, can load the same skills. How they authenticate to Scout's APIs (Trino, report-viewer, XNAT) is a separate decision.

### Open WebUI turns skills on for Scout models

Scout models get `builtinTools.skills: true`, which gives the model `view_skill` and `read_skill_file`. Bootstrap owns the Scout skills, keeps them active with public read access, and re-pushes them on every run, the same way it handles tools and models. Open WebUI lists every skill a user can read for every model, so there is no per-model skill list.

### A site replaces the whole directory

A site points one inventory setting, `scout_knowledge_dir`, at its own copy, and ansible builds the ConfigMap from that. There are no layers and no merging of shared and site content. A site with different tables needs a different `core.md` anyway, and writing shared content generic enough for every site would make it worse for all of them.

## Consequences

- The always-loaded prompt shrinks. In testing, a 1,340-word core plus skills used about half the input tokens of the full prompt for the same question.
- Loading a skill is an extra tool call, which counts against any upstream rate limits.
- Knowledge is written once for chat and notebooks. Tool instructions stay client specific.
- A site that copies the directory does not get later scout-knowledge changes on its own. It has to diff and merge them itself.

## Alternatives considered

**One `scout` skill with every topic as a reference file.** Tested on the same question. The answers were comparable, but it took an extra read per question and about 25% more input tokens.

**Open WebUI knowledge collections.** Native function calling bypasses the RAG injection that would load them.

**An MCP server for knowledge.** Not needed, since every client here reads skills and accesses Scout data in-cluster. It would add a service to run and a call per lookup. MCP may still have a place in how agents outside the cluster reach Scout's data, which is a separate decision.

## Open questions

- Where `core.md` gets joined with `owui-tools.md` or `notebook.md`: ansible writing the joined files into the ConfigMap, or each client joining them (bootstrap for Open WebUI, pod start for notebooks).
