"""DeepSeek web search and a bounded reader for public HTML pages."""

from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import ssl
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

from ..core.deadline import remaining
from ..core.errors import ModelError, WebLookupError
from .contracts import SearchHit, WebPage
from .http import CompatibleHTTP

IPV6_TRANSLATION = ipaddress.IPv6Network("64:ff9b::/96")


class DeepSeekWebSearch(CompatibleHTTP):
    def __init__(self, api_key: str):
        super().__init__("https://api.deepseek.com", api_key, timeout=6)

    def search(self, query: str, limit: int) -> list[SearchHit]:
        query = query.strip()[:128]
        if not query or limit < 1:
            return []
        limit = min(limit, 50)
        try:
            rows = self.post("/v1/tools/search", {"query": query, "count": limit, "need_content": False}).get("results")
            if not isinstance(rows, list):
                raise ValueError("expected search results")
            return [SearchHit(row["url"], row["title"]) for row in rows[:limit]
                    if isinstance(row, dict) and isinstance(row.get("url"), str) and isinstance(row.get("title"), str)]
        except (ModelError, ValueError) as exc:
            raise WebLookupError("网页搜索服务暂不可用。") from exc


def public_address(url: str) -> tuple[str, int, str]:
    if len(url) > 2048 or any(c.isspace() or ord(c) < 32 for c in url):
        raise ValueError("invalid URL")
    target = urlsplit(url)
    if target.scheme not in {"http", "https"} or not target.hostname or target.username is not None or target.password is not None:
        raise ValueError("invalid URL")
    port = 443 if target.scheme == "https" else 80
    if target.port not in {None, port}:
        raise ValueError("invalid port")
    hostname = target.hostname.encode("idna").decode("ascii")
    if "%" in hostname:
        raise ValueError("invalid hostname")
    addresses = [ipaddress.ip_address(info[4][0]) for info in socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)]
    if not addresses or any(not address.is_global or address.is_multicast or getattr(address, "is_site_local", False)
                            or any(getattr(address, kind, None) is not None for kind in ("ipv4_mapped", "sixtofour", "teredo"))
                            or address in IPV6_TRANSLATION for address in addresses):
        raise ValueError("non-public address")
    return hostname, port, str(addresses[0])


class PageText(HTMLParser):
    BREAKS = {"p", "div", "article", "section", "li", "br", "h1", "h2", "h3", "td", "tr", "dl", "dd"}
    HIDDEN = {"script", "style", "noscript", "header", "footer", "nav", "svg", "aside", "form", "template"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[str] = []
        self.buffer: list[str] = []
        self.hidden: list[str] = []
        self.in_title = False
        self.in_head = False
        self.title = ""
        self.publisher: str | None = None
        self.published_at: str | None = None

    def flush(self):
        block = " ".join("".join(self.buffer).split())
        if block:
            self.blocks.append(block)
        self.buffer.clear()

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDDEN:
            self.flush()
            self.hidden.append(tag)
        elif tag in self.BREAKS:
            self.flush()
        elif tag == "title":
            self.in_title = True
        elif tag == "head":
            self.in_head = True
        elif tag == "meta" and not self.hidden:
            metadata = dict(attrs)
            key = (metadata.get("property") or metadata.get("name") or "").lower()
            value = (metadata.get("content") or "").strip()[:150]
            if key == "og:site_name" and value:
                self.publisher = value
            if key in {"article:published_time", "datepublished"} and re.match(r"\d{4}-\d{2}-\d{2}", value):
                self.published_at = value[:10]

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()
        elif tag in self.BREAKS:
            self.flush()
        elif tag == "title":
            self.in_title = False
        elif tag == "head":
            self.in_head = False

    def handle_data(self, data):
        if self.in_title and not self.hidden:
            self.title = (self.title + data)[:200]
        elif not self.in_head and not self.hidden:
            self.buffer.append(data)


class PublicPageReader:
    MAX_BYTES = 512 * 1024

    def read(self, hit: SearchHit) -> WebPage:
        url = hit.url
        try:
            for _ in range(3):
                target = urlsplit(url)
                remaining()
                host, port, address = public_address(url)
                cls = http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
                kwargs = {"context": ssl.create_default_context()} if target.scheme == "https" else {}
                connection = cls(host, port, timeout=remaining(4), **kwargs)
                # Reuse the checked address for the socket, while TLS verifies the original hostname.
                connection._create_connection = lambda endpoint, *args: socket.create_connection((address, port), *args)
                try:
                    path = quote(target.path or "/", safe="/%:@!$&'()*+,;=-._~")
                    if target.query:
                        path += "?" + quote(target.query, safe="%:/?@!$&'()*+,;=-._~")
                    connection.request("GET", path, headers={"Accept": "text/html", "Accept-Encoding": "identity",
                                                             "User-Agent": "Wine-QA/1.0"})
                    active_socket = connection.sock
                    with connection.getresponse() as response:
                        location = response.getheader("Location")
                        if response.status in {301, 302, 303, 307, 308} and location:
                            url = urljoin(url, location)
                            continue
                        return self._page(response, active_socket, url, hit.title)
                finally:
                    connection.close()
        except (OSError, http.client.HTTPException, ValueError, LookupError) as exc:
            raise WebLookupError("无法读取或核对该公开网页。") from exc
        raise WebLookupError("公开网页重定向次数过多。")

    def _page(self, response: http.client.HTTPResponse, active_socket: socket.socket | None,
              url: str, title: str) -> WebPage:
        if response.status != 200 or response.headers.get_content_type() not in {"text/html", "application/xhtml+xml"}:
            raise ValueError("expected public HTML")
        if response.getheader("Content-Encoding", "identity").lower() != "identity":
            raise ValueError("unexpected content encoding")
        body = bytearray()
        while len(body) <= self.MAX_BYTES:
            timeout = remaining(4)
            if active_socket is not None:
                active_socket.settimeout(timeout)
            block = response.read1(min(8192, self.MAX_BYTES + 1 - len(body)))
            if not block:
                break
            body.extend(block)
        if len(body) > self.MAX_BYTES:
            raise ValueError("oversize page")
        encoding = response.headers.get_content_charset()
        if not encoding:
            match = re.search(rb"<meta[^>]*charset\s*=\s*[\"']?([\w-]+)", body[:8192], re.I)
            encoding = match[1].decode("ascii") if match else "utf-8"
        parser = PageText()
        parser.feed(body.decode(encoding, errors="replace"))
        parser.close()
        parser.flush()
        return WebPage(url=url, title=parser.title.strip() or title[:200], blocks=tuple(parser.blocks),
                       publisher=parser.publisher, published_at=parser.published_at)
