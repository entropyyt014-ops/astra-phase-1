"""Fetch evidence from one confirmed, allowlisted public Python page."""

from collections import Counter
from datetime import datetime, timezone
from html.parser import HTMLParser
import http.client
import re
import unicodedata
from urllib.parse import urlsplit

from .https_transport import TransportError, open_https


SOURCES = {
    "python-314": {
        "url": "https://docs.python.org/3/whatsnew/3.14.html",
        "title": "What's New in Python 3.14",
    },
    "python-release": {
        "url": "https://www.python.org/downloads/release/python-3140/",
        "title": "Python 3.14.0 release",
    },
}

_PATHS = {
    "docs.python.org": re.compile(
        r"/3(?:\.[0-9]{1,2})?/(?:whatsnew|library|tutorial|reference|howto)/"
        r"[a-z0-9][a-z0-9_.-]{0,99}\.html",
        re.ASCII,
    ),
    "www.python.org": re.compile(
        r"/(?:downloads/release/python-[0-9]{3,5}/|about/(?:gettingstarted/)?)",
        re.ASCII,
    ),
}
_HEADER_LIMIT = 64 * 1024
_BODY_LIMIT = 2 * 1024 * 1024
_TEXT_LIMIT = 1_500_000
_EXCERPT_LIMIT = 3_600
_BLOCK_LIMIT = 12_000
_SUPPORTED_CHARSETS = {"utf-8", "utf8", "us-ascii", "ascii", "iso-8859-1", "windows-1252"}
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_BLOCKS = _HEADINGS | {
    "article", "blockquote", "dd", "div", "dl", "dt", "li", "main", "ol", "p",
    "pre", "section", "table", "td", "th", "tr", "ul",
}
_HIDDEN = {
    "aside", "footer", "form", "header", "iframe", "nav", "noscript", "object",
    "script", "style", "svg", "template",
}
_VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
    "param", "source", "track", "wbr",
}
_STOP_WORDS = {
    "about", "after", "and", "are", "can", "change", "changed", "changes",
    "could", "does", "for", "from",
    "had", "has", "have", "how", "into", "its", "may", "new", "please", "should",
    "some", "tell", "than", "that", "the", "their", "them", "then", "there",
    "these", "this", "through", "use", "used", "using", "was", "were", "what",
    "when", "where", "which", "who", "will", "with", "would", "you",
}


class ReaderError(Exception):
    def __init__(self, code, message, status=None):
        super().__init__(message)
        self.code = code
        self.status = status


def _approved_url(url):
    message = "Choose an approved HTTPS page on docs.python.org or www.python.org."
    if (not isinstance(url, str) or len(url) > 512 or not url.isascii() or
            not url.startswith("https://") or any(char in url for char in "?#[\\]%") or
            any(not 33 <= ord(char) <= 126 for char in url)):
        raise ReaderError("source_not_approved", message)
    target = urlsplit(url)
    host = target.hostname
    if (host not in _PATHS or target.netloc not in (host, f"{host}:443") or
            not _PATHS[host].fullmatch(target.path) or ".." in target.path):
        raise ReaderError("source_not_approved", message)
    return f"https://{host}{target.path}"


def approve_source(source_id, source_url=None):
    if source_id == "custom":
        return _approved_url(source_url)
    if isinstance(source_id, str) and source_id in SOURCES:
        approved = SOURCES[source_id]["url"]
        if source_url in (None, "", approved):
            return approved
    raise ReaderError("source_not_approved", "Choose an approved public source.")


def _plain(text):
    return " ".join("".join(
        char for char in text
        if char.isspace() or unicodedata.category(char) not in ("Cc", "Cf", "Cs")
    ).split())


class _EvidenceHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.elements = []
        self.fragments = []
        self.title_fragments = []
        self.blocks = []

    def _flush(self):
        text = _plain("".join(self.fragments))
        self.fragments.clear()
        if text:
            heading = any(tag in _HEADINGS for tag, *_ in self.elements)
            preferred = bool(self.elements and self.elements[-1][2])
            self.blocks.append((text, heading, preferred))
            if len(self.blocks) > _BLOCK_LIMIT:
                raise ReaderError("source_too_large", "The source has too many text sections.")

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        role = attributes.get("role")
        hidden = (tag in _HIDDEN or "hidden" in attributes or
                  attributes.get("aria-hidden") == "true" or
                  role in ("navigation", "complementary", "banner", "contentinfo") or
                  "headerlink" in (attributes.get("class") or "").split())
        preferred = tag in ("main", "article") or role == "main"
        if self.elements:
            _, parent_hidden, parent_preferred = self.elements[-1]
            hidden |= parent_hidden
            preferred |= parent_preferred
        if tag in _BLOCKS:
            self._flush()
        if tag not in _VOID:
            self.elements.append((tag, hidden, preferred))
            if len(self.elements) > 256:
                raise ReaderError("malformed_source", "The HTML source is nested too deeply.")
        elif tag == "br" and not hidden:
            self.fragments.append(" ")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.elements) - 1, -1, -1):
            if self.elements[index][0] == tag:
                if tag in _BLOCKS or tag == "body":
                    self._flush()
                del self.elements[index:]
                break

    def handle_data(self, data):
        if not self.elements or self.elements[-1][1]:
            return
        if self.elements[-1][0] == "title":
            self.title_fragments.append(data)
        elif all(tag != "head" for tag, *_ in self.elements):
            self.fragments.append(data)

    def finish(self):
        self.close()
        self._flush()
        title = _plain("".join(self.title_fragments))
        if not title:
            title = next((text for text, heading, _ in self.blocks if heading), "")
        if any(preferred for _, _, preferred in self.blocks):
            self.blocks = [block for block in self.blocks if block[2]]
        return title, self.blocks


def _terms(text):
    terms = set()
    for word in re.findall(r"[a-z0-9]{3,}", text.lower()):
        if word in _STOP_WORDS:
            continue
        word = re.sub(r"(?:ing|ed|s)$", "", word) if len(word) > 5 else word
        terms.add(word)
    return terms


def _excerpt(blocks, question):
    if not blocks:
        return ""

    def passage(start, matched):
        end = min(start + 12, len(blocks))
        for index in range(matched + 1, end):
            if blocks[index][1]:
                end = index
                break
        return "\n\n".join(text for text, _, _ in blocks[start:end])

    wanted = _terms(question[:2_000])
    if not wanted:
        return passage(0, 2)[:_EXCERPT_LIMIT].strip()
    matches = [_terms(text) & wanted for text, _, _ in blocks]
    counts = Counter(term for match in matches for term in match)
    if not counts:
        return passage(0, 2)[:_EXCERPT_LIMIT].strip()

    starts = []
    heading = None
    chars_since_heading = 0
    for index, (text, is_heading, _) in enumerate(blocks):
        if is_heading:
            heading = index
            chars_since_heading = 0
        nearby = heading is not None and index - heading <= 4 and chars_since_heading < 700
        starts.append(heading if nearby else index)
        chars_since_heading += len(text)

    def relevance(index):
        match = matches[index]
        section = starts[index]
        return (
            len(match),
            len(matches[section]) if blocks[section][1] else 0,
            not blocks[index][1],
            sum(1 / counts[term] for term in match),
            min(len(blocks[index][0]), 180),
        )

    ranked = sorted((index for index, match in enumerate(matches) if match), key=relevance, reverse=True)
    first = ranked[0]
    primary = passage(starts[first], first)
    if blocks[starts[first]][1]:
        for other in ranked[1:]:
            start = starts[other]
            if (len(matches[other]) == len(matches[first]) and blocks[start][1] and
                    abs(start - starts[first]) >= 12):
                secondary = passage(start, other)
                return primary[:1_800].strip() + "\n\n…\n\n" + secondary[:1_790].strip()
    return primary[:_EXCERPT_LIMIT].strip()


def _read_body(response):
    status = response.status
    if 300 <= status < 400:
        raise ReaderError("source_redirect", "The source redirected. Use its approved canonical URL.", status)
    if status != 200:
        raise ReaderError("source_http_error", f"The public source returned HTTP {status}.", status)

    content_types = response.headers.get_all("Content-Type", [])
    media_type = response.headers.get_content_type()
    if len(content_types) != 1 or media_type not in ("text/html", "text/plain"):
        raise ReaderError("source_media_type", "The source did not return HTML or plain text.", status)
    if response.headers.get_content_disposition() == "attachment":
        raise ReaderError("source_media_type", "The source returned a downloadable attachment.", status)
    encodings = [value.strip().lower() for value in response.headers.get_all("Content-Encoding", [])]
    if encodings not in ([], ["identity"]):
        raise ReaderError("source_encoding", "The source returned unsupported compression.", status)
    charset = response.headers.get_content_charset() or "utf-8"
    if charset not in _SUPPORTED_CHARSETS:
        raise ReaderError("source_encoding", "The source returned an unsupported character encoding.", status)

    transfers = [value.strip().lower() for value in response.headers.get_all("Transfer-Encoding", [])]
    lengths = response.headers.get_all("Content-Length", [])
    if transfers not in ([], ["chunked"]) or len(lengths) > 1 or (transfers and lengths):
        raise ReaderError("malformed_source", "The source returned malformed response framing.", status)
    size = None
    if lengths:
        length = lengths[0].strip()
        if not re.fullmatch(r"[0-9]{1,12}", length):
            raise ReaderError("malformed_source", "The source returned an invalid response size.", status)
        size = int(length)
        if size > _BODY_LIMIT:
            raise ReaderError("source_too_large", "The source exceeded the response size limit.", status)
    body = response.read(_BODY_LIMIT + 1)
    if size is not None and len(body) != size:
        raise ReaderError("malformed_source", "The source response ended early.", status)
    if len(body) > _BODY_LIMIT:
        raise ReaderError("source_too_large", "The source exceeded the response size limit.", status)
    text = body.decode(charset, errors="replace")
    if len(text) > _TEXT_LIMIT:
        raise ReaderError("source_too_large", "The source exceeded the decoded text limit.", status)
    return text, media_type, len(body)


def read_source(url, question=""):
    url = _approved_url(url)
    target = urlsplit(url)
    request = (
        f"GET {target.path} HTTP/1.1\r\n"
        f"Host: {target.hostname}\r\n"
        "User-Agent: Astra-Phase-1-Public-Reader/1.0\r\n"
        "Accept: text/html, text/plain\r\n"
        "Accept-Encoding: identity\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    status = None
    try:
        with open_https(
            target.hostname, dns_timeout=5, connect_timeout=7, read_timeout=6,
            total_timeout=18, header_limit=_HEADER_LIMIT, wire_limit=2 * _BODY_LIMIT + _HEADER_LIMIT,
        ) as transport:
            transport.sendall(request)
            with transport.response() as response:
                status = response.status
                text, media_type, body_bytes = _read_body(response)
    except TransportError as exc:
        if exc.code in ("headers_too_large", "wire_too_large"):
            raise ReaderError("source_too_large", "The source exceeded the response size limit.", status) from None
        messages = {
            "dns_timeout": "The public source DNS lookup timed out.",
            "unsafe_address": "The public source resolved to an unsafe address.",
            "tls_failure": "The public source TLS certificate or session could not be verified.",
            "timeout": "The public source request timed out.",
        }
        message = messages.get(exc.code, "The public source could not be reached over direct HTTPS.")
        raise ReaderError(f"source_{exc.code}", message, status) from None
    except (http.client.HTTPException, ValueError):
        raise ReaderError("malformed_source", "The source returned a malformed HTTP response.", status) from None

    if media_type == "text/html":
        parser = _EvidenceHTML()
        try:
            parser.feed(text)
            title, blocks = parser.finish()
        except ReaderError as exc:
            exc.status = status
            raise
    else:
        title = ""
        paragraphs = re.split(r"\r?\n\s*\r?\n", text, maxsplit=_BLOCK_LIMIT)
        if len(paragraphs) > _BLOCK_LIMIT:
            raise ReaderError("source_too_large", "The source has too many text sections.", status)
        blocks = [(part, False, False) for raw in paragraphs if (part := _plain(raw))]
    excerpt = _excerpt(blocks, question)
    if not excerpt:
        raise ReaderError("source_no_evidence", "The public source returned no readable evidence.", status)
    return {
        "id": "S1",
        "url": url,
        "title": (title or target.path.rsplit("/", 1)[-1] or target.hostname)[:180],
        "excerpt": excerpt,
        "status": status,
        "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "media_type": media_type,
        "bytes": body_bytes,
    }
