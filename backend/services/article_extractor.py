"""Fetch a public article and extract its readable text with SSRF protection."""

import gzip
import ipaddress
import json
import logging
import socket
import zlib
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import urljoin, urlsplit

import httpx
import urllib3
from bs4 import BeautifulSoup
from pydantic import HttpUrl, TypeAdapter, ValidationError
from starlette.concurrency import run_in_threadpool

from backend.core.exceptions import ArticleExtractionError

logger = logging.getLogger("news_verification.article_extractor")
article_url = TypeAdapter(HttpUrl)
MAX_ARTICLE_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 4

_BROWSER_NAV_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Encoding": "gzip, deflate, identity",
    "Accept-Language": "en-US,en;q=0.9",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
}

_BOILERPLATE_SELECTORS = (
    "script", "style", "nav", "header", "footer", "aside", "form", "noscript",
    "[role='navigation']", "[role='banner']", "[role='complementary']",
    ".advertisement", ".ad-container", ".related-articles", ".comments",
    ".social-share", ".newsletter", ".cookie-banner",
)


@dataclass
class ExtractedArticle:
    url: str
    title: str
    content: str
    publisher: str
    published_date: str | None = None
    author: str | None = None
    canonical_url: str | None = None
    modified_date: str | None = None
    extraction_method: str = "html"
    extraction_status: str = "EXTRACTED"
    evidence_quality: str = "FULL_TEXT"


def _decode_body(data: bytes, encoding: str) -> Optional[bytes]:
    """Decode identity, gzip, or deflate payloads within MAX_ARTICLE_BYTES."""
    if encoding in ("", "identity"):
        return data
    try:
        if encoding == "gzip":
            decompressed = gzip.decompress(data)
        elif encoding == "deflate":
            try:
                decompressed = zlib.decompress(data)
            except zlib.error:
                decompressed = zlib.decompress(data, -zlib.MAX_WBITS)
        else:
            return None
        return decompressed[:MAX_ARTICLE_BYTES]
    except Exception:
        return None


def _extract_json_ld(soup: BeautifulSoup) -> dict[str, Any]:
    """Extract article metadata and articleBody from JSON-LD scripts if present."""
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text()
        if not raw or not raw.strip():
            continue
        try:
            payload = json.loads(raw)
        except Exception:
            continue

        nodes = payload if isinstance(payload, list) else [payload]
        expanded: list[dict[str, Any]] = []
        for node in nodes:
            if isinstance(node, dict):
                expanded.append(node)
                graph = node.get("@graph")
                if isinstance(graph, list):
                    expanded.extend(item for item in graph if isinstance(item, dict))

        for item in expanded:
            body = item.get("articleBody")
            if isinstance(body, str) and len(body.strip()) >= 80:
                author_val = item.get("author")
                author_name = None
                if isinstance(author_val, dict):
                    author_name = author_val.get("name")
                elif isinstance(author_val, list) and author_val:
                    first = author_val[0]
                    author_name = first.get("name") if isinstance(first, dict) else str(first)
                elif isinstance(author_val, str):
                    author_name = author_val
                return {
                    "title": (item.get("headline") or item.get("name") or "").strip(),
                    "content": body.strip(),
                    "published_date": item.get("datePublished"),
                    "modified_date": item.get("dateModified"),
                    "author": author_name.strip() if isinstance(author_name, str) and author_name.strip() else None,
                }
    return {}


class ArticleExtractor:
    def __init__(self, timeout: int = 10, min_length: int = 100, firecrawl_service=None):
        self.timeout = timeout
        self.min_length = min_length
        self.firecrawl_service = firecrawl_service

    def is_public_url(self, url: str) -> bool:
        """Return True if URL is valid HTTP/HTTPS and resolves exclusively to public IPs."""
        try:
            self._public_destination(url)
            return True
        except Exception:
            return False

    def _public_destination(self, url: str):
        try:
            validated = article_url.validate_python(url)
            parsed = urlsplit(str(validated))
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            if validated.username is not None or validated.password is not None:
                raise ValueError("Credentials are not allowed")
        except (ValidationError, ValueError) as exc:
            raise ArticleExtractionError("Invalid URL format. Use an HTTP or HTTPS article URL without credentials.") from exc

        addresses = socket.getaddrinfo(parsed.hostname, port, type=socket.SOCK_STREAM)
        if not addresses:
            raise ArticleExtractionError("The article host could not be resolved.")
        for address in addresses:
            ip = ipaddress.ip_address(address[4][0])
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                raise ArticleExtractionError("Article links must point to a public web server.")
        return parsed, port, addresses[0][4][0]

    def _download(self, url: str) -> tuple[str, bytes]:
        for _ in range(MAX_REDIRECTS + 1):
            parsed, port, address = self._public_destination(url)
            timeout = urllib3.Timeout(connect=self.timeout, read=self.timeout)
            if parsed.scheme == "https":
                pool = urllib3.HTTPSConnectionPool(
                    address, port=port, timeout=timeout, cert_reqs="CERT_REQUIRED",
                    server_hostname=parsed.hostname, assert_hostname=parsed.hostname
                )
            else:
                pool = urllib3.HTTPConnectionPool(address, port=port, timeout=timeout)

            path = parsed.path or "/"
            if parsed.query:
                path += "?" + parsed.query
            try:
                response = pool.urlopen(
                    "GET", path,
                    headers={"Host": parsed.netloc, **_BROWSER_NAV_HEADERS},
                    redirect=False, retries=False, preload_content=False
                )
                try:
                    location = response.get_redirect_location()
                    if location:
                        url = urljoin(parsed.geturl(), location)
                        continue
                    if not 200 <= response.status < 300:
                        if response.status in (401, 403, 429):
                            raise ArticleExtractionError(
                                "The article could not be opened. Try pasting the claim text instead.",
                                details={"http_status": response.status},
                            )
                        break
                    content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                    encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
                    if content_type not in ("text/html", "application/xhtml+xml"):
                        break
                    raw_data = response.read(MAX_ARTICLE_BYTES, decode_content=False)
                    data = _decode_body(raw_data, encoding)
                    if data is not None:
                        return parsed.geturl(), data
                    break
                finally:
                    response.close()
            finally:
                pool.close()
        raise ArticleExtractionError("The article could not be opened. Try pasting the claim text instead.")

    async def _download_async(self, url: str, client: httpx.AsyncClient) -> tuple[str, bytes]:
        """Async HTTPX streaming fetch with per-hop SSRF validation, loop guard, and bounded size."""
        current_url = url
        seen_urls: set[str] = set()
        for _ in range(MAX_REDIRECTS + 1):
            if current_url in seen_urls:
                raise ArticleExtractionError("The article redirected in a loop. Try pasting the claim text instead.")
            seen_urls.add(current_url)
            parsed, _, _ = await run_in_threadpool(self._public_destination, current_url)
            async with client.stream(
                "GET",
                parsed.geturl(),
                headers=_BROWSER_NAV_HEADERS,
                follow_redirects=False,
            ) as response:
                if response.is_redirect:
                    location = response.headers.get("location")
                    if location:
                        current_url = urljoin(parsed.geturl(), location)
                        continue
                if not 200 <= response.status_code < 300:
                    if response.status_code in (401, 403, 429):
                        raise ArticleExtractionError(
                            "The article could not be opened. Try pasting the claim text instead.",
                            details={"http_status": response.status_code},
                        )
                    break
                content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if content_type not in ("text/html", "application/xhtml+xml"):
                    break
                content_length = response.headers.get("content-length")
                if content_length and content_length.isdigit() and int(content_length) > MAX_ARTICLE_BYTES:
                    break
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    if not chunk:
                        continue
                    remaining = MAX_ARTICLE_BYTES - total
                    if remaining <= 0:
                        break
                    chunks.append(chunk[:remaining])
                    total += min(len(chunk), remaining)
                    if total >= MAX_ARTICLE_BYTES:
                        break
                return parsed.geturl(), b"".join(chunks)
        raise ArticleExtractionError("The article could not be opened. Try pasting the claim text instead.")

    def _parse_html(self, final_url: str, data: bytes) -> Optional[ExtractedArticle]:
        """Parse HTML bytes using Newspaper3k, JSON-LD, and boilerplate-cleaned BeautifulSoup."""
        publisher = (urlsplit(final_url).hostname or "").removeprefix("www.")
        soup = BeautifulSoup(data, "html.parser")
        canonical_tag = soup.find("link", rel=lambda v: v and "canonical" in v)
        canonical_url = canonical_tag.get("href", "").strip() if canonical_tag else None
        if canonical_url and not canonical_url.startswith(("http://", "https://")):
            canonical_url = urljoin(final_url, canonical_url)

        # 1. Try JSON-LD structured articleBody first (cleanest metadata & zero boilerplate)
        ld_data = _extract_json_ld(soup)
        if ld_data.get("content") and len(ld_data["content"]) >= self.min_length:
            ld_title = ld_data.get("title") or (soup.title.get_text(strip=True) if soup.title else "")
            if ld_title:
                return ExtractedArticle(
                    final_url,
                    ld_title,
                    ld_data["content"],
                    publisher,
                    published_date=ld_data.get("published_date"),
                    modified_date=ld_data.get("modified_date"),
                    author=ld_data.get("author"),
                    canonical_url=canonical_url or final_url,
                    extraction_method="json_ld",
                    extraction_status="EXTRACTED",
                    evidence_quality="FULL_TEXT",
                )

        # 2. Try Newspaper3k parser
        try:
            from newspaper import Article, Config
            config = Config()
            config.fetch_images = False
            article = Article(final_url, config=config)
            article.set_html(str(soup))
            article.parse()
            if article.title and len(article.text) >= self.min_length:
                return ExtractedArticle(
                    final_url, article.title.strip(), article.text.strip(), publisher,
                    published_date=str(article.publish_date) if article.publish_date else None,
                    author=", ".join(article.authors) or None,
                    canonical_url=canonical_url or final_url,
                    extraction_method="newspaper3k",
                    extraction_status="EXTRACTED",
                    evidence_quality="FULL_TEXT",
                )
        except Exception as exc:
            logger.debug("Newspaper parser failed (%s). Trying BeautifulSoup extraction.", type(exc).__name__)

        # 3. Clean boilerplate & extract <article>/<main>/<p>
        for selector in _BOILERPLATE_SELECTORS:
            for tag in soup.select(selector):
                tag.decompose()

        title_meta = soup.find("meta", property="og:title")
        title = (title_meta.get("content", "") if title_meta else "").strip()
        if not title and soup.title:
            title = soup.title.get_text(strip=True)

        container = soup.find("article") or soup.find("main") or soup
        paragraphs = [p.get_text(" ", strip=True) for p in container.find_all("p")]
        if sum(len(p) for p in paragraphs if len(p) > 30) < self.min_length and container is not soup:
            paragraphs = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
        content = "\n\n".join(p for p in paragraphs if len(p) > 30)

        date_meta = soup.find("meta", property="article:published_time") or soup.find("meta", attrs={"name": "pubdate"})
        mod_meta = soup.find("meta", property="article:modified_time")
        if title and len(content) >= self.min_length:
            return ExtractedArticle(
                final_url,
                title,
                content,
                publisher,
                published_date=date_meta.get("content") if date_meta else None,
                modified_date=mod_meta.get("content") if mod_meta else None,
                canonical_url=canonical_url or final_url,
                extraction_method="beautifulsoup",
                extraction_status="EXTRACTED",
                evidence_quality="FULL_TEXT",
            )
        return None

    def _try_firecrawl(self, clean_url: str) -> Optional[ExtractedArticle]:
        if not self.firecrawl_service or not self.firecrawl_service.is_configured():
            return None
        self._public_destination(clean_url)
        scraped = self.firecrawl_service.scrape_url(clean_url)
        if not scraped:
            return None
        return ExtractedArticle(
            url=scraped["url"],
            title=scraped["title"],
            content=scraped["content"],
            publisher=scraped["publisher"],
            published_date=scraped.get("published_date"),
            author=scraped.get("author"),
            canonical_url=scraped["url"],
            extraction_method="firecrawl",
            extraction_status="EXTRACTED",
            evidence_quality="FULL_TEXT",
        )

    def extract(self, url: str) -> ExtractedArticle:
        clean_url = url.strip()
        try:
            final_url, data = self._download(clean_url)
        except ArticleExtractionError as exc:
            fc_article = self._try_firecrawl(clean_url) if exc.details.get("http_status") else None
            if fc_article is not None:
                return fc_article
            raise
        except (OSError, urllib3.exceptions.HTTPError) as exc:
            logger.info("Article download failed (%s)", type(exc).__name__)
            fc_article = self._try_firecrawl(clean_url)
            if fc_article is not None:
                return fc_article
            raise ArticleExtractionError("The article could not be reached. Try pasting the claim text instead.") from exc

        parsed = self._parse_html(final_url, data)
        if parsed is not None:
            return parsed

        fc_article = self._try_firecrawl(clean_url)
        if fc_article is not None:
            return fc_article
        raise ArticleExtractionError("Readable article text could not be extracted. Try pasting the claim text instead.")

    async def extract_async(
        self,
        url: str,
        client: Optional[httpx.AsyncClient] = None,
        *,
        allow_firecrawl: bool = True,
    ) -> ExtractedArticle:
        """Non-blocking async extraction sharing an HTTPX client pool."""
        clean_url = url.strip()
        owns_client = client is None
        active_client = client or httpx.AsyncClient(timeout=self.timeout)
        try:
            try:
                final_url, data = await self._download_async(clean_url, active_client)
            except ArticleExtractionError as exc:
                if allow_firecrawl and exc.details.get("http_status"):
                    fc_article = await run_in_threadpool(self._try_firecrawl, clean_url)
                    if fc_article is not None:
                        return fc_article
                raise
            except (httpx.HTTPError, OSError) as exc:
                logger.info("Async article download failed (%s)", type(exc).__name__)
                if allow_firecrawl:
                    fc_article = await run_in_threadpool(self._try_firecrawl, clean_url)
                    if fc_article is not None:
                        return fc_article
                raise ArticleExtractionError("The article could not be reached. Try pasting the claim text instead.") from exc

            parsed = await run_in_threadpool(self._parse_html, final_url, data)
            if parsed is not None:
                return parsed

            if allow_firecrawl:
                fc_article = await run_in_threadpool(self._try_firecrawl, clean_url)
                if fc_article is not None:
                    return fc_article
            raise ArticleExtractionError("Readable article text could not be extracted. Try pasting the claim text instead.")
        finally:
            if owns_client:
                await active_client.aclose()
