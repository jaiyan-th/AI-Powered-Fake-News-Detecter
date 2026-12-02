"""Fetch a public article and extract its readable text."""

import gzip
import ipaddress
import json
import logging
import socket
import zlib
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import urljoin, urlsplit

import urllib3
from bs4 import BeautifulSoup
from pydantic import HttpUrl, TypeAdapter, ValidationError

from backend.core.exceptions import ArticleExtractionError

logger = logging.getLogger("news_verification.article_extractor")
article_url = TypeAdapter(HttpUrl)
MAX_ARTICLE_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 4


@dataclass
class ExtractedArticle:
    url: str
    title: str
    content: str
    publisher: str
    published_date: str | None = None
    author: str | None = None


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
        return decompressed[: MAX_ARTICLE_BYTES + 1]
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
                    "author": author_name.strip() if isinstance(author_name, str) and author_name.strip() else None,
                }
    return {}


class ArticleExtractor:
    def __init__(self, timeout: int = 12, min_length: int = 100, firecrawl_service=None):
        self.timeout = timeout
        self.min_length = min_length
        self.firecrawl_service = firecrawl_service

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
                    headers={
                        "Host": parsed.netloc,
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
                    },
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

    def _try_firecrawl(self, clean_url: str) -> Optional[ExtractedArticle]:
        if not self.firecrawl_service or not self.firecrawl_service.is_configured():
            return None
        # Validate SSRF safety before delegating to Firecrawl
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

        publisher = urlsplit(final_url).hostname.removeprefix("www.")
        soup = BeautifulSoup(data, "html.parser")

        # 1. Try newspaper3k parser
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
                    author=", ".join(article.authors) or None
                )
        except Exception as exc:
            logger.info("Newspaper parser failed (%s). Trying structured/paragraph extraction.", type(exc).__name__)

        # 2. Try JSON-LD structured articleBody (common on modern SSR/React news sites)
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
                    author=ld_data.get("author"),
                )

        # 3. Clean HTML and extract <article>/<main>/<p> paragraphs
        for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form", "noscript"]):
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
        if title and len(content) >= self.min_length:
            return ExtractedArticle(final_url, title, content, publisher, date_meta.get("content") if date_meta else None)
        fc_article = self._try_firecrawl(clean_url)
        if fc_article is not None:
            return fc_article
        raise ArticleExtractionError("Readable article text could not be extracted. Try pasting the claim text instead.")
