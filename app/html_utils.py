"""Pure-stdlib HTML sanitization (allowlist) and UTF-8 character truncation for WeChat drafts."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser

# Official WeChat draft field character limits
MAX_TITLE_CHARS = 64
MAX_AUTHOR_CHARS = 8
MAX_DIGEST_CHARS = 120

_ALLOWED_TAGS = frozenset(
    {
        "section",
        "div",
        "p",
        "br",
        "hr",
        "span",
        "strong",
        "b",
        "em",
        "i",
        "u",
        "s",
        "del",
        "ins",
        "sub",
        "sup",
        "mark",
        "small",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "ul",
        "ol",
        "li",
        "blockquote",
        "pre",
        "code",
        "a",
        "img",
        "table",
        "thead",
        "tbody",
        "tfoot",
        "tr",
        "th",
        "td",
        "caption",
        "figure",
        "figcaption",
        "dl",
        "dt",
        "dd",
    }
)

_VOID_TAGS = frozenset({"br", "hr", "img"})

# Tags whose inner content must be discarded completely
_DROP_CONTENT_TAGS = frozenset(
    {
        "script",
        "style",
        "iframe",
        "object",
        "embed",
        "noscript",
        "template",
        "svg",
        "math",
        "textarea",
        "title",
        "head",
    }
)

_GLOBAL_ALLOWED_ATTRS = frozenset({"style", "title", "align", "dir", "lang", "class"})

_TAG_ALLOWED_ATTRS: dict[str, frozenset[str]] = {
    "a": frozenset({"href", "target", "rel"}),
    "img": frozenset({"src", "alt", "width", "height"}),
    "td": frozenset({"colspan", "rowspan", "width", "height", "valign"}),
    "th": frozenset({"colspan", "rowspan", "width", "height", "valign"}),
    "table": frozenset({"width", "border", "cellpadding", "cellspacing"}),
    "ol": frozenset({"start", "type"}),
}

_CTRL_AND_WS_RE = re.compile(r"[\x00-\x20\x7f]+")
_CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_UNSAFE_CSS_RE = re.compile(
    r"(?:expression\s*\(|javascript\s*:|vbscript\s*:|url\s*\(|behavior\s*:|-moz-binding|@import)",
    re.IGNORECASE,
)


def truncate_utf8_chars(text: str, max_chars: int) -> str:
    """Safely normalize whitespace and truncate to `max_chars` Unicode characters (UTF-8 clean)."""
    cleaned = re.sub(r"[\r\n\t]+", " ", (text or "")).strip()
    if max_chars <= 0:
        return ""
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars == 1:
        return cleaned[:1]
    return cleaned[: max_chars - 1].rstrip() + "…"


def _is_safe_url(value: str, *, allow_hash: bool = False, allow_mailto: bool = False) -> bool:
    if not value:
        return False
    # Decode nested entities (e.g. &#106;avascript:, &#x6a;avascript:) and strip control/whitespace
    decoded = html.unescape(html.unescape(value)).strip()
    compact = _CTRL_AND_WS_RE.sub("", decoded).lower()
    if not compact:
        return False
    if allow_hash and compact.startswith("#"):
        return True
    if compact.startswith("http://") or compact.startswith("https://"):
        return True
    if allow_mailto and compact.startswith("mailto:"):
        return True
    # Allow root-relative paths like /api/articles/... (disallow protocol-relative //)
    if compact.startswith("/") and not compact.startswith("//"):
        return True
    return False


def _sanitize_style(style_val: str) -> str:
    if not style_val:
        return ""
    decoded = html.unescape(style_val)
    cleaned = _CSS_COMMENT_RE.sub("", decoded)
    safe_decls: list[str] = []
    for part in cleaned.split(";"):
        decl = part.strip()
        if not decl or ":" not in decl:
            continue
        if _UNSAFE_CSS_RE.search(decl):
            continue
        safe_decls.append(decl)
    return ";".join(safe_decls)


class _WeChatHTMLSanitizer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._out: list[str] = []
        self._skip_stack: list[str] = []
        self._open_tags: list[str] = []

    def _clean_attrs(self, tag: str, attrs: list[tuple[str, str | None]]) -> list[tuple[str, str]]:
        allowed = _GLOBAL_ALLOWED_ATTRS | _TAG_ALLOWED_ATTRS.get(tag, frozenset())
        cleaned: list[tuple[str, str]] = []
        seen: set[str] = set()
        for raw_name, raw_val in attrs:
            name = (raw_name or "").strip().lower()
            if not name or name.startswith("on") or name not in allowed or name in seen:
                continue
            val = "" if raw_val is None else str(raw_val)
            if name == "href":
                if not _is_safe_url(val, allow_hash=True, allow_mailto=True):
                    continue
            elif name == "src":
                if not _is_safe_url(val, allow_hash=False, allow_mailto=False):
                    continue
            elif name == "style":
                val = _sanitize_style(val)
                if not val:
                    continue
            elif name == "target":
                if val.strip().lower() not in ("_blank", "_self"):
                    continue
            seen.add(name)
            cleaned.append((name, val))
        return cleaned

    def _format_start_tag(self, tag: str, attrs: list[tuple[str, str]]) -> str:
        if not attrs:
            return f"<{tag}>"
        attr_str = " ".join(f'{k}="{html.escape(v, quote=True)}"' for k, v in attrs)
        return f"<{tag} {attr_str}>"

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = (tag or "").strip().lower()
        if t in _DROP_CONTENT_TAGS:
            self._skip_stack.append(t)
            return
        if self._skip_stack:
            return
        if t not in _ALLOWED_TAGS:
            return
        safe_attrs = self._clean_attrs(t, attrs)
        self._out.append(self._format_start_tag(t, safe_attrs))
        if t not in _VOID_TAGS:
            self._open_tags.append(t)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = (tag or "").strip().lower()
        if t in _DROP_CONTENT_TAGS or self._skip_stack:
            return
        if t not in _ALLOWED_TAGS:
            return
        safe_attrs = self._clean_attrs(t, attrs)
        if t in _VOID_TAGS:
            self._out.append(self._format_start_tag(t, safe_attrs))
        else:
            self._out.append(self._format_start_tag(t, safe_attrs) + f"</{t}>")

    def handle_endtag(self, tag: str) -> None:
        t = (tag or "").strip().lower()
        if self._skip_stack:
            if t == self._skip_stack[-1]:
                self._skip_stack.pop()
            return
        if t not in _ALLOWED_TAGS or t in _VOID_TAGS:
            return
        if t in self._open_tags:
            while self._open_tags:
                top = self._open_tags.pop()
                self._out.append(f"</{top}>")
                if top == t:
                    break

    def handle_data(self, data: str) -> None:
        if self._skip_stack or not data:
            return
        self._out.append(html.escape(data, quote=False))

    def get_html(self) -> str:
        while self._open_tags:
            self._out.append(f"</{self._open_tags.pop()}>")
        return "".join(self._out).strip()


def sanitize_wechat_html(html_content: str) -> str:
    """Allowlist-sanitize HTML for WeChat draft upload and admin preview."""
    if not html_content:
        return ""
    sanitizer = _WeChatHTMLSanitizer()
    sanitizer.feed(html_content)
    sanitizer.close()
    return sanitizer.get_html()


_MD_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_MD_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_MD_UL_RE = re.compile(r"^\s*[-*+]\s+(.+)$")
_MD_OL_RE = re.compile(r"^\s*\d+\.\s+(.+)$")
_MD_QUOTE_RE = re.compile(r"^\s*>\s?(.*)$")


def _render_inline_md(text: str) -> str:
    """Render inline Markdown formatting to HTML with code-span protection."""
    code_spans: list[str] = []

    def _save_code(match: re.Match[str]) -> str:
        idx = len(code_spans)
        inner = html.escape(match.group(1), quote=False)
        code_spans.append(
            f'<code style="background:#f1f5f9;padding:1px 5px;border-radius:4px;font-size:13px;">{inner}</code>'
        )
        return f"\x00CODE{idx}\x00"

    protected = re.sub(r"`([^`\n]+)`", _save_code, text)
    escaped = html.escape(protected, quote=False)

    # Images before links so ![alt](url) isn't captured as [alt](url)
    escaped = re.sub(
        r"!\[([^\]]*)\]\(([^)\s]+)\)",
        lambda m: (
            f'<img src="{html.escape(html.unescape(m.group(2)), quote=True)}" '
            f'alt="{html.escape(html.unescape(m.group(1)), quote=True)}" '
            f'style="max-width:100%;height:auto;border-radius:6px;margin:8px 0;">'
        ),
        escaped,
    )
    escaped = re.sub(
        r"\[([^\]]+)\]\(([^)\s]+)\)",
        lambda m: (
            f'<a href="{html.escape(html.unescape(m.group(2)), quote=True)}" '
            f'style="color:#2563eb;text-decoration:underline;">{m.group(1)}</a>'
        ),
        escaped,
    )
    escaped = re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"__([^_\n]+)__", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"~~([^~\n]+)~~", r"<del>\1</del>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", escaped)
    escaped = re.sub(
        r"(?:(?<=^)|(?<=[\s(]))_([^_\n]+)_(?=$|[\s.,!?;:)\uff0c\u3002\uff01\uff1f\uff1b\uff1a])",
        r"<em>\1</em>",
        escaped,
    )

    for idx, code_html in enumerate(code_spans):
        escaped = escaped.replace(f"\x00CODE{idx}\x00", code_html)
    return escaped


def markdown_to_wechat_html(markdown_text: str, title: str = "") -> str:
    """Convert Markdown text into WeChat-compatible inline-styled HTML and sanitize it."""
    raw = (markdown_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        if not title.strip():
            return ""
        raw = f"# {title.strip()}"

    lines = raw.split("\n")
    blocks: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        # Fenced code block
        if stripped.startswith("```"):
            code_lines: list[str] = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                code_lines.append(html.escape(lines[i], quote=False))
                i += 1
            if i < n:
                i += 1
            code_body = "\n".join(code_lines)
            blocks.append(
                '<pre style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;'
                'padding:12px 14px;overflow-x:auto;font-size:13px;line-height:1.6;margin:0 0 16px 0;">'
                f"<code>{code_body}</code></pre>"
            )
            continue

        # Headings
        hm = _MD_HEADING_RE.match(stripped)
        if hm:
            level = len(hm.group(1))
            content = _render_inline_md(hm.group(2))
            if level == 1:
                blocks.append(
                    f'<h1 style="margin:0 0 16px 0;font-size:22px;line-height:1.4;color:#0f172a;">{content}</h1>'
                )
            elif level == 2:
                blocks.append(
                    f'<h2 style="margin:22px 0 12px 0;font-size:18px;line-height:1.4;color:#0f172a;'
                    f'border-bottom:1px solid #e2e8f0;padding-bottom:6px;">{content}</h2>'
                )
            elif level == 3:
                blocks.append(
                    f'<h3 style="margin:18px 0 10px 0;font-size:16px;line-height:1.45;color:#1e293b;">{content}</h3>'
                )
            else:
                blocks.append(
                    f'<h{level} style="margin:14px 0 8px 0;font-size:15px;color:#334155;">{content}</h{level}>'
                )
            i += 1
            continue

        # Horizontal rule
        if _MD_HR_RE.match(stripped):
            blocks.append('<hr style="border:none;border-top:1px solid #e2e8f0;margin:18px 0;">')
            i += 1
            continue

        # Blockquote
        if _MD_QUOTE_RE.match(line):
            quote_lines: list[str] = []
            while i < n and (qm := _MD_QUOTE_RE.match(lines[i])):
                qtext = qm.group(1).strip()
                if qtext:
                    quote_lines.append(_render_inline_md(qtext))
                i += 1
            inner_quote = "<br>".join(quote_lines)
            blocks.append(
                '<blockquote style="margin:0 0 16px 0;padding:10px 14px;border-left:4px solid #2563eb;'
                f'background:#f8fafc;color:#475569;border-radius:4px;line-height:1.75;">{inner_quote}</blockquote>'
            )
            continue

        # Unordered list
        if _MD_UL_RE.match(line):
            items: list[str] = []
            while i < n and (um := _MD_UL_RE.match(lines[i])):
                items.append(
                    f'<li style="margin:5px 0;line-height:1.75;color:#1e293b;">{_render_inline_md(um.group(1).strip())}</li>'
                )
                i += 1
            blocks.append(f'<ul style="margin:0 0 16px 0;padding-left:22px;font-size:15px;">{"".join(items)}</ul>')
            continue

        # Ordered list
        if _MD_OL_RE.match(line):
            items = []
            while i < n and (om := _MD_OL_RE.match(lines[i])):
                items.append(
                    f'<li style="margin:5px 0;line-height:1.75;color:#1e293b;">{_render_inline_md(om.group(1).strip())}</li>'
                )
                i += 1
            blocks.append(f'<ol style="margin:0 0 16px 0;padding-left:22px;font-size:15px;">{"".join(items)}</ol>')
            continue

        # Paragraph
        para_parts: list[str] = []
        while i < n:
            cur = lines[i]
            cur_s = cur.strip()
            if (
                not cur_s
                or cur_s.startswith("```")
                or _MD_HEADING_RE.match(cur_s)
                or _MD_HR_RE.match(cur_s)
                or _MD_QUOTE_RE.match(cur)
                or _MD_UL_RE.match(cur)
                or _MD_OL_RE.match(cur)
            ):
                break
            para_parts.append(_render_inline_md(cur_s))
            i += 1
        if para_parts:
            blocks.append(
                f'<p style="margin:0 0 16px 0;line-height:1.85;font-size:16px;color:#1f2937;">'
                f'{"<br>".join(para_parts)}</p>'
            )

    wrapped = (
        '<section style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,PingFang SC,Microsoft YaHei,sans-serif;'
        'max-width:680px;margin:0 auto;padding:12px 8px;color:#1f2937;">'
        f'{"".join(blocks)}'
        "</section>"
    )
    return sanitize_wechat_html(wrapped)
