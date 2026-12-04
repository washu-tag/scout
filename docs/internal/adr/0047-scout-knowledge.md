# ADR 0047: Scout Knowledge for Chat and Coding Agents

**Date:** 2026-12
**Status:** Accepted
**Decision Owner:** TAG Team

## Context

Everything Scout chat knows lives in one system prompt, `helm/open-webui-bootstrap/files/payloads/scout-system-prompt.md`: rules for every query, the full table and column reference, SQL patterns, tool instructions, charting guidance and clinical domain notes. It was inlined because native function calling skips Open WebUI's RAG injection, so knowledge collections never reach the model. Each new topic makes it longer.

Chat is also no longer the only client. Notebook pods now work with Claude Code and Codex, and they know nothing about Scout. A PHI-approved Claude desktop app may come later and would need the same knowledge.

Some of this knowledge is site-specific. The `reports` tables, the `_epic_view` family and the domain notes may not be needed at other sites. Another site could build its own importer and get different tables.

All of these clients (Open WebUI, Claude Code, Codex and VS Code chat) now read the same skill format: a folder with a `SKILL.md` (a name and a one-line description in frontmatter, then instructions) and optional reference files. Open WebUI 0.13, Claude Code, Codex and Claude org skills all load it, and all of them list only the name and description up front and load the rest when a question matches.

## Goals

- Keep the always-on rules short enough that the model follows all of them, and bring in detailed guidance only for the questions that need it, so it isn't lost in a long prompt.
- Write Scout's knowledge once for every agent: chat, Claude Code, Codex and VS Code chat.
- Make answers to hard questions more consistent: the same question gets the same kind of query, and the model asks or says what it chose when a question is ambiguous.
- Make it easy to add clinical domain knowledge and share it between sites
- Let a site add, replace or drop knowledge without forking it.

## Decision

### Knowledge is markdown in one directory

```
scout-knowledge/
  core.md                tables, columns and query rules, the same in every client
  skills/                skills for every client
    scout-report-search/
      SKILL.md
      references/        liver.md, neuro.md, longitudinal.md
  owui/
    owui.md              Open WebUI: who the assistant is, its tools, how it replies
    skills/              Open WebUI only, e.g. scout-charting
  notebook/
    notebook.md          notebooks: the scout SDK, keeping report text out of context
    skills/              notebooks only
```

`core.md` is always loaded into Open WebUI, Claude Code and Codex, after the client's own file, so it holds nothing client-specific. Skills are instructions for using Scout's tools well on one kind of task, such as searching report text or charting. Knowledge about a clinical domain goes in one of a skill's references (`references/liver.md`), which the model reads only when a question needs it, so the list of skills stays short while domains grow. A skill that only makes sense in one client, such as charting with an Open WebUI tool, goes in that client's `skills/`. The model loads a skill when the question matches its description.

The directory sits at the top of the repo, `scout-knowledge/`, not inside any chart, as it is now shared by multiple services.

### Each client gets the same files

Ansible publishes the directory as one ConfigMap, joining each client's file with `core.md`. Open WebUI's bootstrap Job pushes the system prompt and skills through the Open WebUI API on every deploy. Notebook pods mount the files read-only where Claude Code and Codex look for admin-managed instructions and skills, so updates reach every user on their next pod start.

| Client | Always loaded | Skills |
|---|---|---|
| Open WebUI (chat) | `owui.md` + `core.md` as the system prompt | shared + `owui/skills/` |
| Claude Code (notebooks) | `notebook.md` + `core.md` as the managed `CLAUDE.md` | shared + `notebook/skills/` |
| Codex (notebooks) | the same text as Codex's managed developer instructions | shared + `notebook/skills/` |
| VS Code chat (notebooks) | the same text as an instructions file | shared + `notebook/skills/` |

Codex has no admin `AGENTS.md`, so the text goes in its admin `requirements.toml` as `additional_developer_instructions`, which users can't override and which loads alongside their own `AGENTS.md`. In both agents, users can still add their own skills and instructions in their home directory.

Agents outside the cluster, such as a Claude desktop app, could load the same skills. How they authenticate to Scout's APIs (Trino, report-viewer, XNAT) is a separate decision.

### Open WebUI turns skills on for Scout models

Scout models have Open WebUI's skill tools turned on. Bootstrap keeps Scout's skills active and readable by every user. The skill tools can also edit any skill the user can write to, and Open WebUI lets admins write to every skill by default, so Scout turns off `BYPASS_ADMIN_ACCESS_CONTROL`. Admins then follow sharing like other users, and an admin's chat can't inadvertently change site-wide Scout skills.

### A site adds or replaces files

A site can point `scout_knowledge_site_dir` at a directory with the same layout. Its files are added to the shared ones, and a file at the same path replaces the shared file. A site can also drop shared files it doesn't need with `scout_knowledge_exclude`, a list of skill folders or single files. Files are combined one by one, so to replace a whole skill a site excludes it and ships its own. A skill name can't be in both `skills/` and a client's `skills/`; the deploy fails until one is excluded or renamed. A site with different tables ships its own `core.md`, and a site's clinical domains are references it adds to a skill.

## Consequences

- The always-loaded prompt shrinks.
- Loading a skill is an extra tool call, which counts against any upstream rate limits.
- Knowledge is written once for chat and notebooks. Tool instructions stay client specific.
- A site that replaces a file, such as `core.md`, keeps it in step with later shared changes itself.
- Admins no longer see other users' private workspace items (skills, models, knowledge, prompts, tools). Admin panel access, analytics, and admin chat viewing are unchanged.

## Alternatives considered

**One skill per clinical topic.** Each topic loads in one step, but the list of skills grows with every domain a site adds, and a site has to name and describe each one well enough to be found. Task skills with domains as references keeps the list short; a domain question costs one extra read.

**Open WebUI knowledge collections.** Native function calling bypasses the RAG injection that would load them.

**An MCP server for knowledge.** Not needed, since every client here reads skills and accesses Scout data in-cluster. It would add a service to run and a call per lookup. MCP may still have a place in how agents outside the cluster reach Scout's data, which is a separate decision.
