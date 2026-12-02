"""Retrieve a small set of attributed excerpts for one public question."""

import hashlib
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.parse import urlsplit

from ..clients.contracts import PageReader, SearchHit, WebSearch
from ..core.deadline import QuestionTimeout, remaining
from ..core.errors import WebLookupError
from ..core.text import normalized_alias
from ..schemas.response import KnowledgeChunk, Source
from .fallback import QuestionScope


def _priority(hit: SearchHit) -> int:
    try:
        host = (urlsplit(hit.url).hostname or "").lower()
    except ValueError:
        return 0
    if host.endswith((".gov.cn", ".edu.cn", ".gov")) or host in {"wsetglobal.com", "www.wsetglobal.com", "oiv.int", "www.oiv.int"}:
        return 2
    return int("官网" in hit.title or "官方网站" in hit.title)


class WebEvidenceLookup:
    def __init__(self, search: WebSearch, reader: PageReader):
        self.search, self.reader = search, reader

    def collect(self, scope: QuestionScope) -> tuple[list[KnowledgeChunk], list[Source], int]:
        hits = self.search.search(scope.web_query, 5)
        results, sources, seen = [], [], set()
        attempts = 0
        targets = tuple(normalized_alias(term) for term in scope.entity_terms if term)
        topics = tuple(normalized_alias(term) for term in scope.web_terms)
        for hit in sorted(hits, key=_priority, reverse=True):
            if hit.url in seen:
                continue
            if attempts == 3:
                break
            seen.add(hit.url)
            attempts += 1
            try:
                remaining()
                page = self.reader.read(hit)
            except QuestionTimeout:
                break
            except WebLookupError:
                continue
            try:
                checked = urlsplit(page.url)
            except ValueError:
                continue
            if checked.scheme not in {"http", "https"} or not checked.hostname or checked.username is not None:
                continue
            url = checked._replace(fragment="").geturl()
            source_id = "WEB-" + hashlib.sha256(url.encode()).hexdigest()[:12]
            if any(source.source_id == source_id for source in sources):
                continue
            title = unescape(page.title).strip()[:200] or checked.hostname
            title_text = normalized_alias(title)
            excerpts = []
            for paragraph in page.blocks:
                text = normalized_alias(paragraph)
                if len(text) < 16 or not any(term in text for term in topics):
                    continue
                if not any(term in text or term in title_text for term in targets):
                    continue
                if len(paragraph) > 700:
                    position = min((paragraph.lower().find(term.lower()) for term in scope.web_terms
                                    if term.lower() in paragraph.lower()), default=0)
                    paragraph = paragraph[max(0, position - 160):max(0, position - 160) + 700]
                if paragraph not in excerpts:
                    excerpts.append(paragraph)
                if len(excerpts) == 2:
                    break
            if not excerpts:
                continue
            sources.append(Source(source_id=source_id, title=title, url=url, publisher=page.publisher or checked.hostname,
                                  evidence_form="public_web", retrieved_at=datetime.now(timezone(timedelta(hours=8))).date().isoformat(),
                                  published_at=page.published_at))
            results.append(KnowledgeChunk(knowledge_id=source_id, title=title, text="\n".join(excerpts),
                                          fact_scope="公开网页资料", category="public_web", entity_ids=[],
                                          source_ids=[source_id], text_type="网页正文摘录"))
        return results, sources, attempts
