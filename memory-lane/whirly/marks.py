"""The little markdown a press release is written in (Justin, #interfaces.other-web, 19 Dec 2026: "Can we use wiki
markup / md?"), drawn as HTML for its page and as wikitext for PickiPedia.

Only what a press release needs: headings (#, ##, ###), paragraphs (a single line break stays one), lists (- or *,
and 1.), quotes (>), **bold**, *italics*, `code`, [links](https://...) and bare https links. Everything else is
text. For HTML, the text is escaped before any of it is turned into markup, so nothing typed becomes a tag, and
a link goes only to http(s) or mailto.
"""

import html
import re

HEADING = re.compile(r'^(#{1,3})\s+(.*)$')
BULLET = re.compile(r'^[-*]\s+(.*)$')
NUMBERED = re.compile(r'^\d{1,3}[.)]\s+(.*)$')
QUOTE = re.compile(r'^>\s?(.*)$')
CODE = re.compile(r'`([^`\n]+)`')
LINK = re.compile(r'\[([^\]\n]+)\]\(((?:https?://|mailto:)[^)\s]+)\)')
BARE = re.compile(r'(?<![("\[=])\b(https?://[^\s<>()\[\]]+[^\s<>()\[\].,;:!?\'"])')
BOLD = re.compile(r'\*\*(?=\S)(.+?)(?<=\S)\*\*')
ITALIC = re.compile(r'(?<![*\w])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![*\w])')


def blocks(text):
    """[(kind, lines)]: 'h1'..'h3' (one line), 'ul', 'ol', 'quote' (their items' or lines' text), 'p' (its lines)."""
    out = []
    for chunk in re.split(r'\n\s*\n', (text or '').replace('\r\n', '\n').strip()):
        lines = [line.rstrip() for line in chunk.split('\n') if line.strip()]
        if not lines:
            continue
        heading = HEADING.match(lines[0])
        if len(lines) == 1 and heading:
            out.append((f'h{len(heading.group(1))}', [heading.group(2)]))
        elif all(BULLET.match(line) for line in lines):
            out.append(('ul', [BULLET.match(line).group(1) for line in lines]))
        elif all(NUMBERED.match(line) for line in lines):
            out.append(('ol', [NUMBERED.match(line).group(1) for line in lines]))
        elif all(QUOTE.match(line) for line in lines):
            out.append(('quote', [QUOTE.match(line).group(1) for line in lines]))
        else:
            if heading:                                   # a heading with its paragraph under it, no blank line
                out.append((f'h{len(heading.group(1))}', [heading.group(2)]))
                lines = lines[1:]
            out.append(('p', lines))
    return out


def _inline(text, code, link, bold, italic, escape):
    kept = []

    def keep(rendered):
        kept.append(rendered)
        return f'\x00{len(kept) - 1}\x00'
    text = CODE.sub(lambda m: keep(code(escape(m.group(1)))), text)
    text = LINK.sub(lambda m: keep(link(m.group(2), _inline(m.group(1), code, link, bold, italic, escape))), text)
    text = BARE.sub(lambda m: keep(link(m.group(1), escape(m.group(1)))), text)
    text = escape(text)
    text = BOLD.sub(lambda m: bold(m.group(1)), text)
    text = ITALIC.sub(lambda m: italic(m.group(1)), text)
    return re.sub(r'\x00(\d+)\x00', lambda m: kept[int(m.group(1))], text)


def _html_inline(text):
    return _inline(text, code=lambda t: f'<code>{t}</code>',
                   link=lambda url, t: f'<a href="{html.escape(url, quote=True)}" rel="noopener">{t}</a>',
                   bold=lambda t: f'<strong>{t}</strong>', italic=lambda t: f'<em>{t}</em>',
                   escape=lambda t: html.escape(t, quote=False))


def to_html(text):
    out = []
    for kind, lines in blocks(text):
        if kind.startswith('h'):
            level = int(kind[1]) + 1                     # the release's own title is the page's h1
            out.append(f'<h{level}>{_html_inline(lines[0])}</h{level}>')
        elif kind in ('ul', 'ol'):
            out.append(f'<{kind}>' + ''.join(f'<li>{_html_inline(i)}</li>' for i in lines) + f'</{kind}>')
        elif kind == 'quote':
            out.append('<blockquote><p>' + '<br>'.join(_html_inline(line) for line in lines) + '</p></blockquote>')
        else:
            out.append('<p>' + '<br>'.join(_html_inline(line) for line in lines) + '</p>')
    return '\n'.join(out)


def _wiki_escape(text):
    # What wikitext would take as markup of its own: templates, links, tables, tags.
    return re.sub(r"(\{\{|\}\}|\[\[|\]\]|''|<|~~~)", lambda m: f'<nowiki>{m.group(1)}</nowiki>', text)


def _wiki_inline(text):
    return _inline(text, code=lambda t: f'<code>{t}</code>', link=lambda url, t: f'[{url} {t}]',
                   bold=lambda t: f"'''{t}'''", italic=lambda t: f"''{t}''", escape=_wiki_escape)


def to_wikitext(text):
    out = []
    for kind, lines in blocks(text):
        if kind.startswith('h'):
            marks = '=' * (int(kind[1]) + 1)
            out.append(f'{marks} {_wiki_inline(lines[0])} {marks}')
        elif kind in ('ul', 'ol'):
            out.append('\n'.join(('*' if kind == 'ul' else '#') + ' ' + _wiki_inline(i) for i in lines))
        elif kind == 'quote':
            out.append('<blockquote>' + '<br>\n'.join(_wiki_inline(line) for line in lines) + '</blockquote>')
        else:
            out.append('<br>\n'.join(_wiki_inline(line) for line in lines))
    return '\n\n'.join(out)
