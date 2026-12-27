from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Optional

from opening_fenix.core.logger import logger
from opening_fenix.core.utils import get_base_path, is_public_version


@dataclass(frozen=True)
class HelpTable:
    headers: list[str]
    rows: list[list[str]]


@dataclass(frozen=True)
class HelpSection:
    heading: str
    paragraphs: list[str] = field(default_factory=list)
    bullets: list[str] = field(default_factory=list)
    table: Optional[HelpTable] = None
    diagram: str = ""


@dataclass(frozen=True)
class HelpCategory:
    id: str
    title: str
    icon: str = ""


@dataclass(frozen=True)
class HelpArticle:
    id: str
    category: str
    title: str
    summary: str
    sidebar_title: str = ""
    keywords: list[str] = field(default_factory=list)
    sections: list[HelpSection] = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    public_only: bool = False


def get_help_file_path(lang_code: str) -> str:
    """Resolves assets/help/<lang_code>.json with dev-mode and language fallbacks."""
    candidates: list[str] = []
    normalized = (lang_code or "en").strip().lower()
    for code in (normalized, "en", "de"):
        if code not in candidates:
            candidates.append(code)

    base_path = get_base_path()
    dev_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

    for code in candidates:
        path = os.path.join(base_path, "assets", "help", f"{code}.json")
        if os.path.exists(path):
            return path
        dev_path = os.path.join(dev_root, "assets", "help", f"{code}.json")
        if os.path.exists(dev_path):
            return dev_path

    return os.path.join(base_path, "assets", "help", f"{normalized}.json")


def _parse_section(raw: dict) -> HelpSection:
    raw_table = raw.get("table")
    table: Optional[HelpTable] = None
    if isinstance(raw_table, dict):
        headers = [str(h) for h in raw_table.get("headers", [])]
        rows = [[str(cell) for cell in row] for row in raw_table.get("rows", []) if isinstance(row, list)]
        if headers or rows:
            table = HelpTable(headers=headers, rows=rows)

    return HelpSection(
        heading=str(raw.get("heading", "")),
        paragraphs=[str(p) for p in raw.get("paragraphs", [])],
        bullets=[str(b) for b in raw.get("bullets", [])],
        table=table,
        diagram=str(raw.get("diagram", "")),
    )


_HELP_CONTENT_CACHE: dict[tuple[str, bool, int], tuple[list[HelpCategory], list[HelpArticle]]] = {}


def load_help_content(
    lang_code: Optional[str] = None,
    include_public_only: Optional[bool] = None,
) -> tuple[list[HelpCategory], list[HelpArticle]]:
    """Loads localized help categories and articles from assets/help/<lang>.json with mtime caching."""
    if lang_code is None:
        from opening_fenix.core.translation import translator
        lang_code = translator.current_lang or "de"

    if include_public_only is None:
        include_public_only = is_public_version()

    path = get_help_file_path(lang_code)
    if not os.path.exists(path):
        logger.warning(f"Help content file not found: {path}")
        return [], []

    try:
        mtime_ns = os.stat(path).st_mtime_ns
    except OSError:
        mtime_ns = 0
    cache_key = (lang_code, bool(include_public_only), mtime_ns)
    cached = _HELP_CONTENT_CACHE.get(cache_key)
    if cached is not None:
        return list(cached[0]), list(cached[1])

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as exc:
        logger.error(f"Failed to load help content from {path}: {exc}")
        return [], []

    categories: list[HelpCategory] = []
    for raw_cat in data.get("categories", []):
        if not isinstance(raw_cat, dict) or not raw_cat.get("id"):
            continue
        categories.append(
            HelpCategory(
                id=str(raw_cat["id"]),
                title=str(raw_cat.get("title", raw_cat["id"])),
                icon=str(raw_cat.get("icon", "")),
            )
        )

    articles: list[HelpArticle] = []
    for raw_art in data.get("articles", []):
        if not isinstance(raw_art, dict) or not raw_art.get("id"):
            continue
        public_only = bool(raw_art.get("public_only", False))
        if public_only and not include_public_only:
            continue
        sections = [
            _parse_section(sec)
            for sec in raw_art.get("sections", [])
            if isinstance(sec, dict)
        ]
        articles.append(
            HelpArticle(
                id=str(raw_art["id"]),
                category=str(raw_art.get("category", "")),
                title=str(raw_art.get("title", raw_art["id"])),
                summary=str(raw_art.get("summary", "")),
                sidebar_title=str(raw_art.get("sidebar_title", "")),
                keywords=[str(k) for k in raw_art.get("keywords", [])],
                sections=sections,
                related=[str(r) for r in raw_art.get("related", [])],
                public_only=public_only,
            )
        )

    _HELP_CONTENT_CACHE[cache_key] = (categories, articles)
    return list(categories), list(articles)


def _article_search_fields(article: HelpArticle) -> tuple[str, str, str, str, str]:
    title = article.title.lower()
    keywords = " ".join(article.keywords).lower()
    summary = article.summary.lower()
    headings_parts: list[str] = []
    body_parts: list[str] = []

    for section in article.sections:
        if section.heading:
            headings_parts.append(section.heading.lower())
        body_parts.extend(p.lower() for p in section.paragraphs)
        body_parts.extend(b.lower() for b in section.bullets)
        if section.table:
            body_parts.extend(h.lower() for h in section.table.headers)
            for row in section.table.rows:
                body_parts.extend(cell.lower() for cell in row)

    return title, keywords, summary, " ".join(headings_parts), " ".join(body_parts)


def search_articles(articles: list[HelpArticle], query: str) -> list[HelpArticle]:
    """Filters and ranks articles matching every whitespace-separated token in query."""
    if not query or not query.strip():
        return list(articles)

    tokens = [tok.lower() for tok in query.strip().split() if tok.strip()]
    if not tokens:
        return list(articles)

    scored: list[tuple[int, int, HelpArticle]] = []
    for index, article in enumerate(articles):
        title, keywords, summary, headings, body = _article_search_fields(article)
        combined = " ".join((title, keywords, summary, headings, body))

        if not all(tok in combined for tok in tokens):
            continue

        score = 0
        for tok in tokens:
            if tok in title:
                score += 10
            if tok in keywords:
                score += 8
            if tok in summary:
                score += 5
            if tok in headings:
                score += 3
            if tok in body:
                score += 1

        scored.append((score, index, article))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in scored]


def get_article_by_id(articles: list[HelpArticle], article_id: str) -> Optional[HelpArticle]:
    """Returns the article matching article_id, or None if missing."""
    for article in articles:
        if article.id == article_id:
            return article
    return None
