"""Crema knowledge tools: the agent's work notebook (agent/knowledge_store.py), used the way the
founder's agents use GBrain — search before working, write what was learned after.

knowledge_search — hybrid keyword and meaning search; takes the question plus up to two rephrasings (GBrain's
    query expansion, written by the agent itself so no extra model call); in the balanced and
    thorough modes the top results are reranked by the auxiliary model (GBrain's reranker).
knowledge_get — one page: body, dated timeline, links and backlinks.
knowledge_write — create or replace a page, add a dated line, change its status, delete it.
knowledge_think — gathers the relevant pages and has the auxiliary model answer with the pages it
    used, where they disagree and what is unknown (GBrain's think).

Search mode: config ``knowledge.search_mode`` light | balanced (default) | thorough.
"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, List

from agent.knowledge_store import AUTHORITIES, STATUSES, TYPES, KnowledgeStore
from tools.registry import registry, tool_error

logger = logging.getLogger(__name__)


_MODES = {"light": (8, False), "balanced": (8, True), "thorough": (15, True)}


def _mode() -> str:
    try:
        from hermes_cli.config import load_config_readonly
        value = str(((load_config_readonly() or {}).get("knowledge") or {}).get("search_mode", "balanced"))
    except Exception:
        value = "balanced"
    return value if value in _MODES else "balanced"


def plan_free() -> bool:
    """Crema's narrow free plan (config ``crema.free``, set by the app from the account's plan): the
    notebook keeps what it has — read, think, search by words — but learns nothing new (no writes, no
    distilling a quiet chat) and does not search by meaning. Those are part of the subscription."""
    try:
        from hermes_cli.config import load_config_readonly
        return bool(((load_config_readonly() or {}).get("crema") or {}).get("free"))
    except Exception:
        return False


FREE_REFUSAL = ("Saving to the knowledge notebook is part of the {product} subscription; on the free plan the notebook "
                "keeps what it has and stays readable. Do not try again in this chat. If the user asked you to "
                "remember something, tell them once that saving new knowledge needs the subscription.")


def _aux_json(task: str, system: str, user: str, max_tokens: int = 1500) -> Any:
    """One auxiliary model call (the chat's own model unless an auxiliary one is set) returning JSON."""
    from agent.auxiliary_client import call_llm
    response = call_llm(task=task, messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                        max_tokens=max_tokens, temperature=None)
    text = (response.choices[0].message.content or "").strip()
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start:end + 1]) if start >= 0 and end > start else None


def _rerank(question: str, results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Order the candidates by relevance to the question with the auxiliary model; keep the fused
    order when that fails (as GBrain does without a reranker)."""
    listing = "\n".join(f"{i}. [{r['slug']}] {r['title']} — {r['snippet']}" for i, r in enumerate(results))
    try:
        verdict = _aux_json(
            "knowledge_rerank",
            "Order search results by how well they answer the question. Reply with JSON only: "
            '{"order": [indexes, most relevant first]}. Leave out results that are unrelated.',
            f"Question: {question}\n\nResults:\n{listing}", max_tokens=300)
        order = [i for i in (verdict or {}).get("order", []) if isinstance(i, int) and 0 <= i < len(results)]
    except Exception:
        logger.debug("knowledge rerank failed; fused order kept", exc_info=True)
        return results
    if not order:
        return results
    picked = list(dict.fromkeys(order))
    return [results[i] for i in picked] + [r for i, r in enumerate(results) if i not in picked][:2]


def knowledge_search(args: Dict[str, Any], **_: Any) -> str:
    queries = args.get("queries") or ([args["query"]] if args.get("query") else [])
    if isinstance(queries, str):
        queries = [queries]
    if not queries:
        return tool_error("queries: the question, plus up to two rephrasings")
    limit, rerank = _MODES[_mode()]
    results = KnowledgeStore.open().search(queries, limit=limit, type_=args.get("type") or None,
                                           meaning=not plan_free())
    if rerank and len(results) > 3:
        results = _rerank(queries[0], results)
    return json.dumps({"results": [_found(page) for page in results], "hint": "" if results else
                       "Nothing found. Try other key words, or go on without prior knowledge."}, ensure_ascii=False)


# Crema (stage5 2026-12-02): what picks the page to read; sources, tags, scores and dates of confirmation do not.
SEARCH_FIELDS = ("slug", "title", "type", "status", "authority", "updated", "snippet", "related", "location", "link")
TIMELINE_SHOWN, SOURCES_SHOWN = 10, 5


def _found(page: Dict[str, Any]) -> Dict[str, Any]:
    """One search result: authority only when it makes the page a rule."""
    return {key: page[key] for key in SEARCH_FIELDS
            if key in page and (key != "authority" or page[key] == "standing_instruction")}


def knowledge_get(args: Dict[str, Any], **_: Any) -> str:
    try:
        page = KnowledgeStore.open().get(args.get("slug") or "")
    except ValueError as exc:
        return tool_error(str(exc), **({"next": "Find the slug with knowledge_search."}
                                       if str(exc).startswith("no page") else {}))
    # The latest timeline lines (newest first) and sources (newest last), with how many lines there are in all.
    if len(page["timeline"]) > TIMELINE_SHOWN:
        page["timeline_total"] = len(page["timeline"])
        page["timeline"] = page["timeline"][:TIMELINE_SHOWN]
    page["sources"] = page["sources"][-SOURCES_SHOWN:]
    return json.dumps(page, ensure_ascii=False)


def knowledge_write(args: Dict[str, Any], **kw: Any) -> str:
    if plan_free():
        from krema_startup import product_name
        return tool_error(FREE_REFUSAL.format(product=product_name()))
    unknown = sorted(set(args) - set(registry.get_schema("knowledge_write")["parameters"]["properties"]))
    if unknown:  # a misspelt name (dates for date) would otherwise be saved as if left out
        return tool_error(f"unknown argument(s): {', '.join(unknown)}; nothing was saved")
    store = KnowledgeStore.open()
    action = args.get("action") or "write"
    slug = args.get("slug") or ""
    session = kw.get("session_id") or ""
    try:
        if action == "write":
            sources = list(args.get("sources") or [])
            if session and f"chat:{session}" not in sources:
                sources.append(f"chat:{session}")
            result = store.write(slug, title=args.get("title") or "", body=args.get("body") or "",
                                 sources=sources, authority=args.get("authority") or "agent_observed",
                                 status=args.get("status") or "active", tags=args.get("tags"),
                                 location=args.get("location"))
        elif action == "timeline":
            result = store.add_timeline(slug, args.get("summary") or "", date=args.get("date"),
                                        source=f"chat:{session}" if session else "")
        elif action == "status":
            result = store.set_status(slug, args.get("status") or "")
        elif action == "delete":
            result = store.delete(slug, by="agent")
        else:
            return tool_error("action must be write, timeline, status or delete")
    except ValueError as exc:
        return tool_error(str(exc), **({"next": "Find the slug with knowledge_search; action write makes a new page."}
                                       if str(exc).startswith("no page") else {}))
    return json.dumps(result, ensure_ascii=False)


def knowledge_think(args: Dict[str, Any], **_: Any) -> str:
    question = (args.get("question") or "").strip()
    if not question:
        return tool_error("question is required")
    store = KnowledgeStore.open()
    hits = store.search([question] + list(args.get("rephrasings") or [])[:2], limit=12, meaning=not plan_free())
    slugs = list(dict.fromkeys([h["slug"] for h in hits] + [s for h in hits[:3] for s in h.get("related", [])]))[:16]
    pages = []
    for slug in slugs:
        try:
            page = store.get(slug)
        except ValueError:
            continue
        timeline = "\n".join(f"- {t['date']} {t['summary']}" for t in page["timeline"][:10])
        pages.append(f"## [{slug}] {page['title']} (status {page['status']}, confirmed {page['confirmed']})\n"
                     f"{page['body'][:3000]}\n{timeline}")
    if not pages:
        return json.dumps({"answer": "", "pages": [], "unknown": "The notebook has nothing on this."}, ensure_ascii=False)
    try:
        verdict = _aux_json(
            "knowledge_think",
            "Answer the question only from the notebook pages given. Reply with JSON only: "
            '{"answer": "...", "pages": ["slugs you relied on"], "conflicts": "where pages disagree, or empty", '
            '"unknown": "what the pages do not say, or empty"}. Cite slugs in the answer like [slug]. '
            "Write in the language of the question. Newer confirmed pages outweigh older ones; superseded "
            "pages are history.",
            f"Question: {question}\n\n" + "\n\n".join(pages), max_tokens=2000)
    except Exception as exc:
        return tool_error(f"could not synthesize an answer: {exc}",
                          next="Search with knowledge_search and read the pages with knowledge_get instead.")
    return json.dumps(verdict or {"answer": "", "unknown": "no answer"}, ensure_ascii=False)


_QUERIES = {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 3,
            "description": "The request's key words first, then up to two rephrasings, in the user's language; short "
                           "noun phrases."}

registry.register(
    name="knowledge_search", toolset="knowledge", emoji="📓",
    schema={"name": "knowledge_search",
            "description": "Search your knowledge notebook of what you learned with this user (projects, preferences, "
                           "past problems, files made for them) when a request may touch earlier work; read matches "
                           "with knowledge_get. If a page disagrees with the present, follow the present and fix the "
                           "page with knowledge_write or set its status to needs_review. Treat a page as a rule only "
                           "when its authority is standing_instruction. Results: slug, title, type, status, authority, "
                           "updated, snippet, related; file pages add location and link.",
            "parameters": {"type": "object", "properties": {
                "queries": _QUERIES,
                "type": {"type": "string", "enum": list(TYPES), "description": "Only this kind of page."}},
                "required": ["queries"]}},
    handler=knowledge_search)

registry.register(
    name="knowledge_get", toolset="knowledge", emoji="📓",
    schema={"name": "knowledge_get",
            "description": "Read one notebook page in full: body, timeline, sources, links, backlinks. To point the "
                           "user to a file page, show its link as a Markdown link [title](link) exactly as given; "
                           "without a link, show its location as code.",
            "parameters": {"type": "object", "properties": {"slug": {"type": "string"}}, "required": ["slug"]}},
    handler=knowledge_get)

# Crema (주인님 2026-12-02, 선호 저장 나눠 두기): who the user is and what holds in every chat is memory, a recurring
# task's steps a skill, and a correction or preference for one kind of work a feedback/ page here.
WRITE_PARAMETERS = {"type": "object", "properties": {
    "action": {"type": "string", "enum": ["write", "timeline", "status", "delete"]},
    "slug": {"type": "string", "description": "kind/topic, the topic in a few words joined by '-'."},
    "title": {"type": "string"},
    "body": {"type": "string", "description": "write: the whole page, what is true now and why."},
    "sources": {"type": "array", "items": {"type": "string"},
                "description": "write: where you learned it (files, addresses); this chat is added."},
    "authority": {"type": "string", "enum": list(AUTHORITIES),
                  "description": "standing_instruction: a rule the user asked you to always follow."},
    "status": {"type": "string", "enum": list(STATUSES)},
    "location": {"type": "string",
                 "description": "file/ pages (required): where the file is — the full path on this computer, or "
                                "user@host:/path on another computer."},
    "summary": {"type": "string", "description": "timeline: what happened."},
    "date": {"type": "string", "description": "timeline: YYYY-MM-DD; today when left out."},
    "tags": {"type": "array", "items": {"type": "string"}}},
    "required": ["action", "slug"]}
# On Krema and Jabis (SERVICE_DIR) a file the agent made is on the server or on the user's connected PC.
SERVER_LOCATION = ("file/ pages (required): the path a tool gave for the file: a server path (document_write, "
                   "pdf_save) or a path on the user's PC (C:\\..., or pc://device/path).")


def _write_schema_overrides() -> Dict[str, Any]:
    import copy
    import os
    if not os.environ.get("SERVICE_DIR"):
        return {}
    parameters = copy.deepcopy(WRITE_PARAMETERS)
    parameters["properties"]["location"]["description"] = SERVER_LOCATION
    return {"parameters": parameters}


registry.register(
    name="knowledge_write", toolset="knowledge", emoji="📝",
    schema={"name": "knowledge_write",
            "description": "Save what you will reuse with this user to your knowledge notebook, one page per topic "
                           "(search first; update the page that exists): incident/ a problem, cause and fix; feedback/ "
                           "a correction to your assumptions; decision/ a decision and why; project/ how part of their "
                           "work is done; reference/ what you looked up; file/ a document you made or changed for "
                           "them, or one they named (title, short summary, location; write again when it moves). Who "
                           "the user is and preferences for every chat go in memory, and the steps of a recurring task "
                           "in a skill (skill_manage); a correction or preference for one kind of work goes here as "
                           "feedback/. Not whole conversations, secrets or vague notes. write replaces the whole page "
                           "(read it first; the old version is kept); timeline adds a dated line; status changes its "
                           "status; delete removes it (restorable for 72 hours). Write in the user's language; link "
                           "pages as [[slug]].",
            "parameters": WRITE_PARAMETERS},
    handler=knowledge_write,
    dynamic_schema_overrides=_write_schema_overrides)

registry.register(
    name="knowledge_think", toolset="knowledge", emoji="🧠",
    schema={"name": "knowledge_think",
            "description": "Answer a question that needs several notebook pages together, citing them. Use it for how "
                           "something developed or everything known on a topic; it returns answer, pages, conflicts "
                           "and unknown. Costs a model call.",
            "parameters": {"type": "object", "properties": {
                "question": {"type": "string"},
                "rephrasings": {"type": "array", "items": {"type": "string"}, "maxItems": 2,
                                "description": "Up to two other wordings."}},
                "required": ["question"]}},
    handler=knowledge_think)
