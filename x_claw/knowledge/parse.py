"""Deterministic HTML-to-text extraction; no model rewrites the source."""
from dataclasses import dataclass
from html.parser import HTMLParser
import re
from urllib.parse import urljoin, urlsplit


@dataclass(frozen=True)
class Parsed:
    title: str
    content: str
    author: str = ''
    published_at: str = ''


class ArticleParser(HTMLParser):
    def __init__(self, url):
        super().__init__(convert_charrefs=True)
        self.url, self.stack, self.output, self.title = url, [], [], []
        self.author = self.published_at = ''
        self.anchors = []
        self.article = []
        self.in_article = 0
        self.has_password = False

    def emit(self, text):
        self.output.append(text)
        if self.in_article:
            self.article.append(text)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'input' and attrs.get('type', '').lower() == 'password':
            self.has_password = True
        hidden = bool(self.stack and self.stack[-1][1]) or tag in {
            'script', 'style', 'noscript', 'nav', 'footer', 'header', 'aside', 'form', 'svg', 'template', 'button'
        } or 'hidden' in attrs or attrs.get('aria-hidden') == 'true'
        if tag == 'meta':
            name = attrs.get('name', attrs.get('property', '')).lower()
            if name == 'author':
                self.author = attrs.get('content', '')[:500]
            if name in {'article:published_time', 'date', 'datepublished'}:
                self.published_at = attrs.get('content', '')[:100]
        if tag not in {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}:
            self.stack.append((tag, hidden))
        if hidden:
            return
        if tag in {'article', 'main'}:
            self.in_article += 1
        if tag in {'p', 'div', 'section', 'article', 'main', 'blockquote', 'pre', 'tr'}:
            self.emit('\n\n')
        if tag in {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}:
            self.emit('\n\n' + '#' * int(tag[1]) + ' ')
        if tag == 'li':
            self.emit('\n- ')
        if tag in {'br', 'hr'}:
            self.emit('\n')
        if tag in {'td', 'th'}:
            self.emit(' | ')
        if tag == 'pre':
            self.emit('```\n')
        if tag == 'a':
            href = urljoin(self.url, attrs.get('href', ''))
            self.anchors.append(href if urlsplit(href).scheme in {'http', 'https'} else '')

    def handle_endtag(self, tag):
        match = next((i for i in range(len(self.stack)-1, -1, -1) if self.stack[i][0] == tag), None)
        if match is None:
            return
        removed = self.stack[match:]
        hidden = self.stack[match][1]
        del self.stack[match:]
        if hidden:
            return
        if tag == 'a' and self.anchors:
            href = self.anchors.pop()
            if href:
                self.emit(f' ({href})')
        if tag == 'pre':
            self.emit('\n```\n')
        if tag in {'p', 'div', 'section', 'li', 'tr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}:
            self.emit('\n')
        self.in_article = max(0, self.in_article - sum(t in {'main', 'article'} and not h for t, h in removed))

    def handle_data(self, data):
        if any(tag == 'title' for tag, _ in self.stack):
            self.title.append(data)
            return
        if self.stack and self.stack[-1][1]:
            return
        if not any(tag in {'pre', 'code'} for tag, _ in self.stack):
            data = re.sub(r'\s+', ' ', data)
        self.emit(data)


def parse_page(page, *, max_chars=120_000):
    try:
        text = page.body.decode(page.charset, errors='replace').lstrip('\ufeff')
    except LookupError as exc:
        raise ValueError('Unsupported page character encoding') from exc
    if page.content_type in {'text/html', 'application/xhtml+xml'}:
        parser = ArticleParser(page.url)
        parser.feed(text)
        if parser.has_password:
            raise ValueError('Login page detected; no article was imported')
        content = ''.join(parser.article or parser.output)
        title = ' '.join(''.join(parser.title).split())[:300]
        author, published = parser.author, parser.published_at
    else:
        content, title, author, published = text, '', '', ''
    content = re.sub(r'\n[ \t]+', '\n', content)
    content = re.sub(r'\n{3,}', '\n\n', content).strip()
    if len(content) < 40:
        raise ValueError('No usable article body; login, scanned PDF and JavaScript-only pages are not supported')
    if len(content) > max_chars:
        raise ValueError('Extracted document exceeds character limit; import a smaller page')
    sample = content[:1500].lower()
    if any(phrase in sample for phrase in ('enable javascript to continue', 'checking your browser', 'verify you are human', 'just a moment...')):
        raise ValueError('Page requires browser verification; article body was not imported')
    title = title or next((line.strip('# ') for line in content.splitlines() if line.strip()), page.url)[:300]
    return Parsed(title, content, author, published)


def chunks(content, size=1600, overlap=180):
    """Character-bounded chunks, preferring paragraphs and retaining section labels."""
    result, start, section = [], 0, ''
    while start < len(content):
        end = min(start + size, len(content))
        if end < len(content):
            boundary = content.rfind('\n', start + size // 2, end)
            if boundary > start:
                end = boundary
        body = content[start:end].strip()
        headings = re.findall(r'^#{1,6}\s+(.+)$', body, re.M)
        if headings:
            section = headings[-1][:200]
        if body:
            result.append({'ordinal': len(result), 'section': section, 'content': body, 'start': start, 'end': end})
        if end == len(content):
            break
        start = max(start + 1, end - overlap)
    return result
