#!/usr/bin/env python3
"""The docs sweep's dumb half: which pages are read next, and a run's page with both sides copied by machine.

re reads documentation against what it documents, a few pages a run (Justin, #docs-tests-qa, 18 Dec 2026:
"make a Task to do the same thing routinely ... You'll have to make a system for this", and a way to see a
suggested change "alongside the code/resources that you are attempting to document"). What is judgement in
that is re's: whether a sentence and a file disagree, and which of the two is wrong. The rest is here, so
that none of it is a model's choice (Artificial Dumb):

    docs_sweep.py next  [--pages 3] [--bytes 24000]   the pages to read this run, and why each; none at the ceiling
    docs_sweep.py queue [--top 20]                    the order, with each page's score and its reasons
    docs_sweep.py page run.json                       a run's page as wikitext, every quotation checked
    docs_sweep.py recheck                             each open finding against the page and the code as they are now
    docs_sweep.py board                               the board as wikitext: the cards waiting, then the queue

State is on the wiki and nowhere else. Each run is a page, Emergent:Re/Docs sweep/<block>, holding a
{{Docs swept}} for each page read and a {{Docs finding}} for each disagreement; this reads them back.
Nothing here writes to the wiki: it prints wikitext, and re saves it.

Which pages. Every page of the namespaces in NAMESPACES that isn't a redirect, isn't a record of its
time (NOT_DOCS: deploy logs, to-do lists, days, audits), and is at least MIN_BYTES long. A page a sweep
found to be a record (kind=record on its {{Docs swept}}) never comes back.

In what order. score = WEIGHT[tier] x base, highest first. tier 0 is what an emergent is told and what
we'd rebuild from (TIERS); 1 is how magenta and the wiki work; 2 is the rest.

    never swept     base = 10 + months since its last edit (at most 10)
    swept before    base = commits to its sources since that sweep (at most 20)
                           + 5 if the page itself has changed since
                           + weeks since that sweep

A page's sources are what its last sweep said it rests on (sources=repo:path; ...), counted with git in
the clones under --repos, on each repository's own deployed branch (BRANCHES, first that exists). A page
with a finding still open is left alone until the finding is closed: reading it again says it twice.

How many. Pages are taken from the top until --pages or --bytes of wikitext is reached; the first is
always taken, whatever its size.

The ceiling. A finding waits for a person only when it needs one: re fixes a page in the run that found it
when her pick is "doc" (the code is the side we want, and only the page is wrong), and the card is written
done. "system", "both" and "unsure" wait for a decision. Findings pile up until someone has time for them
(Justin, 20 Dec 2026: "plan for them to build up for a bit and then be dealt with when we can get to it"),
but no further than --ceiling (CEILING, 20, his number): with that many waiting, `next` gives no page, the
run only rechecks what is waiting, and says so to a person, a reminder each run until the pile is under it.

Rechecking (recheck). For each finding waiting for a decision: is its quotation still on the page as it is now, and are the
lines it showed still in the file on the branch machines run? A quotation gone means someone has changed the
page since, and the finding is closed as moot; lines gone mean the code moved, and the finding wants reading
again. The tool says which; re writes it on the card.

A run's page (page run.json). run.json is what re found:

    {"block": 26659500,
     "pages": [{"page": "Cryptograss:Emergents/Tasks", "rev": 12345, "kind": "doc",
                "sources": ["magenta:memory-lane/conversations/services/tasks.py"], "note": ""}],
     "findings": [{"page": "Cryptograss:Emergents/Tasks", "title": "one line",
                   "says": "the page's own words",
                   "repo": "magenta", "path": "memory-lane/...", "lines": "320-331",
                   "why": "...", "pick": "doc", "fix": "..."}]}

A finding shows a file's lines (repo, path, lines) or what an address answers (url, and grep to keep only
matching lines). Before anything is printed: `says` must be on the page at that revision, word for word
(whitespace aside, review wrappers folded away); the lines are read from git at the commit the branch is
at, never typed; the address is fetched. A finding that fails is refused, by name, and nothing is printed.

Python 3, standard library only. No Django: it runs in an emergent's container, where the poller's
directory is mounted (/opt/mood-poller).
"""

import argparse
import calendar
import json
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

WIKI = 'https://pickipedia.xyz'
AGENT = 'docs-sweep/1.0 (memory-lane poller/docs_sweep.py)'
RUNS = 'Emergent:Re/Docs sweep/'          # each run's page is RUNS + its block
BOARD = 'Emergent:Re/Docs sweep'
GITHUB = 'https://github.com/cryptograss'  # githouse's mirror: where a commit's lines can be linked
NAMESPACES = {3000: 'Cryptograss', 3012: 'Magenta', 4: 'PickiPedia', 12: 'Help'}
MIN_BYTES = 300
NOT_DOCS = [re.compile(p) for p in (
    r'/deploy[ _]logs/', r'^Cryptograss:Delivery-kid-audits/', r'^Cryptograss:Moods/[^/]+/(todo|links|Questions)\b',
    r"^Cryptograss:Moods/[^/]+/(Justin's list|Templates draft)$", r'^Magenta:Days/', r'^Cryptograss:Payments/',
    r'^Cryptograss:Namespace audit', r'^Cryptograss:Todo party$', r'^Cryptograss:Blooms/', r'^Cryptograss:Dead corner',
    r'^Cryptograss:Drill:', r'^Cryptograss:Emergents/([^/]+/)?Tasks/', r'/Draft$', r'[Tt]est', r'probe', r'^PickiPedia:Sandbox')]
TIERS = [
    (0, re.compile(r'^Cryptograss:(Emergents|Moods/Instructions|Instructions|Recovery|Backups|Runbooks|Security|Incidents|'
                   r'Hunter|Maybelle|Delivery-kid|Delivery-driver|Githouse|Wiki hooks|Uphill orders|Pronouns)\b')),
    (1, re.compile(r'^(Magenta:|Help:|Cryptograss:(Mood|Motion|Magenta|Connectome|Bacon graphs|Rabbithole|Video|Arthel|Style guide)\b)')),
]
WEIGHT = {0: 3, 1: 2, 2: 1}
BRANCHES = ('production', 'main', 'master')  # what machines run, where a repository has it; else its primary
REMOTE = 'hunter'
MAX_LINES = 40     # of a file, in one finding: show the lines that matter
PRE = '<pre style="white-space:pre; overflow-x:auto; margin:.4em 0 0 0;">'  # code as it is laid out: scrolled, not wrapped
PICKS = ('doc', 'system', 'both', 'unsure')
CEILING = 20       # decisions waiting, at most, before a run reads no new page (Justin, #docs-tests-qa, 20 Dec 2026)
DAY = 86400.0


# --- the wiki ----------------------------------------------------------------------

class Wiki:
    """PickiPedia, read with GETs and no sign-in."""

    def __init__(self, base=WIKI):
        self.api = base.rstrip('/') + '/api.php'

    def get(self, **params):
        params.update(format='json', formatversion='2')
        req = urllib.request.Request(self.api + '?' + urllib.parse.urlencode(params), headers={'User-Agent': AGENT})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)

    def _all(self, **params):
        """Every page a generator query gives, its properties merged across continuations."""
        found, cont = {}, {}
        while True:
            d = self.get(action='query', **params, **cont)
            for p in d.get('query', {}).get('pages', []):
                found.setdefault(p['title'], {}).update(p)
            if 'continue' not in d:
                return list(found.values())
            cont = d['continue']

    def pages(self, namespaces=NAMESPACES):
        """[{title, rev, length, redirect, edited (epoch), user}] for every page of the namespaces."""
        out = []
        for ns in namespaces:
            for p in self._all(generator='allpages', gapnamespace=ns, gaplimit='500', prop='info|revisions',
                               rvprop='ids|timestamp|user'):
                r = (p.get('revisions') or [{}])[0]
                out.append({'title': p['title'], 'rev': p.get('lastrevid'), 'length': p.get('length', 0),
                            'redirect': bool(p.get('redirect')), 'edited': epoch(r.get('timestamp')), 'user': r.get('user', '')})
        return out

    def runs(self):
        """{title: wikitext} of every run's page."""
        prefix = RUNS.partition(':')[2]
        titles = [p['title'] for p in self._all(generator='allpages', gapnamespace=3010, gapprefix=prefix, gaplimit='500',
                                                prop='info') if p['title'].startswith(RUNS)]
        out = {}
        for i in range(0, len(titles), 40):
            d = self.get(action='query', prop='revisions', rvprop='content', rvslots='main', titles='|'.join(titles[i:i + 40]))
            for p in d['query']['pages']:
                if p.get('revisions'):
                    out[p['title']] = p['revisions'][0]['slots']['main'].get('content', '')
        return out

    def now(self, title):
        """(revision, wikitext) of a page as it is now; (None, '') if it's gone."""
        d = self.get(action='query', titles=title, prop='revisions', rvprop='content|ids', rvslots='main')
        pages = d.get('query', {}).get('pages', [])
        if not pages or not pages[0].get('revisions'):
            return None, ''
        r = pages[0]['revisions'][0]
        return r['revid'], r['slots']['main'].get('content', '')

    def at(self, rev):
        """(title, wikitext) of a revision."""
        d = self.get(action='query', revids=str(rev), prop='revisions', rvprop='content|ids', rvslots='main')
        pages = d.get('query', {}).get('pages', [])
        if not pages or not pages[0].get('revisions'):
            raise Refused(f'no revision {rev} on the wiki')
        return pages[0]['title'], pages[0]['revisions'][0]['slots']['main'].get('content', '')


def epoch(stamp):
    return float(calendar.timegm(time.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ'))) if stamp else 0.0


def fetch(url):
    req = urllib.request.Request(url, headers={'User-Agent': AGENT})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read(2_000_000).decode('utf-8', 'replace')


# --- which pages are docs, and how much each matters ----------------------------------

def is_doc(page):
    return (not page['redirect'] and page['length'] >= MIN_BYTES
            and not any(p.search(page['title']) for p in NOT_DOCS))


def tier(title):
    return next((t for t, pattern in TIERS if pattern.search(title)), 2)


# --- what a run's page says: {{Docs swept}} and {{Docs finding}}, written and read back -----

class Refused(Exception):
    """Why a run's page can't be made as asked."""


def escape(text):
    """Text for inside <pre> or <nowiki>, where the wiki still reads entities and its own closing tag."""
    return text.replace('&', '&amp;').replace('<', '&lt;')


def unescape(text):
    return text.replace('&lt;', '<').replace('&amp;', '&')


def call(name, fields):
    """A template call, a field a line, as parse() reads it back. Empty fields are left out."""
    return '\n'.join(['{{' + name] + [f'|{k}={v}' for k, v in fields.items() if v not in (None, '')] + ['}}'])


OPEN = re.compile(r'^\{\{\s*(Docs swept|Docs finding)\s*$')
FIELD = re.compile(r'^\|\s*([a-z_0-9]+)\s*=(.*)$', re.S)


def parse(text):
    """[(template, {field: value})] for each call on a page, as call() writes them: the name on a line of its
    own, a field a line, }} on a line of its own. Inside <pre> or <nowiki> nothing is a field or an end."""
    out, name, fields, key, verbatim = [], None, None, None, False
    for line in text.split('\n'):
        if name is None:
            m = OPEN.match(line.strip())
            if m:
                name, fields, key, verbatim = m.group(1), {}, None, False
            continue
        m = None if verbatim else FIELD.match(line)
        if not verbatim and line.strip() == '}}':
            out.append((name, {k: v.strip() for k, v in fields.items()}))
            name = None
            continue
        if m:
            key = m.group(1)
            fields[key] = m.group(2)
        elif key:
            fields[key] += '\n' + line
        for tag in ('pre', 'nowiki'):
            opened = len(re.findall(rf'<{tag}\b[^>]*>', line)) - len(re.findall(rf'</{tag}>', line))
            if opened > 0:
                verbatim = True
            elif opened < 0:
                verbatim = False
    return out


def records(runs):
    """What the runs' pages say: ({page: its newest sweep}, [every finding, oldest first]). A sweep is its
    fields plus 'run' (the page it is on) and 'block'; a finding likewise."""
    swept, findings = {}, []
    for title in sorted(runs, key=block_of):
        for name, fields in parse(runs[title]):
            fields.update(run=title, block=block_of(title))
            if name == 'Docs swept' and fields.get('page'):
                swept[fields['page']] = fields
            elif name == 'Docs finding' and fields.get('id'):
                findings.append(fields)
    return swept, findings


def block_of(title):
    tail = title.rsplit('/', 1)[-1]
    return int(tail) if tail.isdigit() else 0


def is_open(finding):
    """Still wanting something: a decision, or the work the decision asked for. "leave" asks for none."""
    return not finding.get('done') and finding.get('decision', '').strip().lower() != 'leave'


def is_waiting(finding):
    """Open and no decision yet: waiting for a person, and counted against the ceiling."""
    return is_open(finding) and not finding.get('decision', '').strip()


def at_ceiling(findings, ceiling=CEILING):
    """How many wait for a person, and whether that is the ceiling or past it."""
    n = sum(1 for f in findings if is_waiting(f))
    return n, n >= ceiling


def sources_of(sweep):
    """[(repo, path)] from sources=repo:path; repo:path."""
    out = []
    for part in (sweep.get('sources') or '').split(';'):
        repo, _, path = part.strip().partition(':')
        if repo:
            out.append((repo, path.strip()))
    return out


def commits_of(sweep):
    """{repo: commit} from commits=repo@sha; repo@sha."""
    return dict(part.strip().split('@', 1) for part in (sweep.get('commits') or '').split(';') if '@' in part)


# --- git: the clones under --repos ------------------------------------------------------

class Repos:
    def __init__(self, root):
        self.root = Path(root)

    def git(self, repo, *args):
        if not re.fullmatch(r'[A-Za-z0-9._-]+', repo) or not (self.root / repo).is_dir():
            raise Refused(f'no clone of {repo} under {self.root}')
        done = subprocess.run(['git', '-C', str(self.root / repo), *args], capture_output=True, text=True, timeout=120)
        if done.returncode != 0:
            raise Refused(f'git {" ".join(args[:3])} in {repo}: {done.stderr.strip()[-200:]}')
        return done.stdout

    def ref(self, repo):
        """The branch machines run: the first of BRANCHES the remote has."""
        have = set(self.git(repo, 'for-each-ref', '--format=%(refname:short)', f'refs/remotes/{REMOTE}').split())
        for branch in BRANCHES:
            if f'{REMOTE}/{branch}' in have:
                return f'{REMOTE}/{branch}'
        raise Refused(f'{repo} has none of {", ".join(BRANCHES)} on {REMOTE}')

    def head(self, repo):
        return self.git(repo, 'rev-parse', self.ref(repo)).strip()

    def since(self, repo, commit, path):
        """How many commits have touched path since commit, on the deployed branch; None if that can't be told."""
        try:
            return int(self.git(repo, 'rev-list', '--count', f'{commit}..{self.ref(repo)}', '--', path or '.').strip())
        except (Refused, ValueError):
            return None

    def lines(self, repo, commit, path, first, last):
        """Lines first..last of path at commit, exactly."""
        if '..' in Path(path).parts or path.startswith('/'):
            raise Refused(f'{path} is not a path inside {repo}')
        whole = self.git(repo, 'show', f'{commit}:{path}').split('\n')
        if whole and whole[-1] == '':
            whole.pop()
        if not 1 <= first <= last <= len(whole):
            raise Refused(f'{repo} {path} has {len(whole)} lines at {commit[:8]}; asked for {first}-{last}')
        if last - first + 1 > MAX_LINES:
            raise Refused(f'{last - first + 1} lines of {path}: at most {MAX_LINES}, the ones that matter')
        return '\n'.join(whole[first - 1:last])


# --- the order -------------------------------------------------------------------------

def score(page, sweep, repos, now):
    """(score, [reasons]) for a page that is due to be considered."""
    weight = WEIGHT[tier(page['title'])]
    if sweep is None:
        months = min((now - page['edited']) / DAY / 30, 10) if page['edited'] else 10
        return weight * (10 + months), ['never swept', f'last edited {int((now - page["edited"]) / DAY)} days ago']
    base, reasons = 0.0, []
    commits = commits_of(sweep)
    changed = 0
    for repo, path in sources_of(sweep):
        n = repos.since(repo, commits[repo], path) if repo in commits else None
        changed += 20 if n is None else n
        if n is None:
            reasons.append(f"{repo}: can't count since its last sweep")
    if changed:
        base += min(changed, 20)
        reasons.append(f'{changed} commits to its sources since')
    if str(page['rev']) != str(sweep.get('rev')):
        base += 5
        reasons.append('the page has changed since')
    weeks = max(0.0, now - (epoch(sweep.get('at')) or now)) / DAY / 7
    base += weeks
    reasons.append(f'swept {weeks:.1f} weeks ago')
    return weight * base, reasons


def queue(pages, swept, findings, repos, now):
    """[{title, tier, length, score, why}] highest first: every doc that is due, and why it is where it is."""
    waiting = {f['page'] for f in findings if is_open(f)}
    out = []
    for page in pages:
        if not is_doc(page):
            continue
        sweep = swept.get(page['title'])
        if sweep and sweep.get('kind') == 'record':
            continue
        if page['title'] in waiting:
            continue
        s, why = score(page, sweep, repos, now)
        out.append({'title': page['title'], 'tier': tier(page['title']), 'length': page['length'], 'rev': page['rev'],
                    'score': round(s, 1), 'why': why})
    return sorted(out, key=lambda q: (-q['score'], q['title']))


def take(ordered, pages=3, size=24000):
    """From the top, until `pages` or `size` bytes of wikitext; the first whatever its size."""
    out, total = [], 0
    for q in ordered:
        if out and (len(out) >= pages or total + q['length'] > size):
            break
        out.append(q)
        total += q['length']
    return out


# --- a run's page -----------------------------------------------------------------------

def fold(text):
    """A page's wikitext as it reads: review wrappers folded away, {{!}} a pipe, whitespace single."""
    out, i = [], 0
    while True:
        j = text.find('{{Bot_proposes|', i)
        if j < 0:
            out.append(text[i:])
            break
        out.append(text[i:j])
        k, depth = j + 2, 1
        while k < len(text) and depth:
            if text.startswith('{{', k):
                depth, k = depth + 1, k + 2
            elif text.startswith('}}', k):
                depth, k = depth - 1, k + 2
            else:
                k += 1
        inner = text[j + len('{{Bot_proposes|'):k - 2]
        m = re.search(r'\|by=[^|]*((?:\|[a-z_]+=[^|]*)*)$', inner, flags=re.S)
        out.append(fold(re.sub(r'^1=', '', inner[:m.start()] if m else inner)))
        i = k
    text = ''.join(out).replace('{{!}}', '|')
    text = re.sub(r'</?proposed\b[^>]*>', '', text)
    return re.sub(r'\s+', ' ', text).strip()


BARE_PIPE = re.compile(r'\[\[[^\]]*\]\]|\{\{[^{}]*\}\}|<nowiki>.*?</nowiki>', re.S)


def prose(what, text, finding):
    """A field re wrote, safe as a template's value: no bare pipe, no line that would end the call."""
    text = (text or '').strip()
    if '|' in BARE_PIPE.sub('', text):
        raise Refused(f'{finding}: a bare | in its {what}; write {{{{!}}}} or put it in <nowiki>')
    if '{{' in re.sub(r'<nowiki>.*?</nowiki>', '', text, flags=re.S).replace('{{!}}', ''):
        raise Refused(f'{finding}: a {{{{ in its {what} would be run as a template; put it in <nowiki>')
    if re.search(r'^\s*\}\}\s*$', text, re.M) or '<pre' in text:
        raise Refused(f'{finding}: its {what} has a line of }}}} or a <pre>, which would break the card')
    return text


def run_page(run, wiki, repos, findings_so_far, now=None):
    """The wikitext of a run's page, or Refused naming what failed."""
    block = int(run['block'])
    at = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now or time.time()))
    # Numbers go on from the last finding of any other run: making this run's page again gives the same ones.
    next_id = 1 + max([int(f['id'][1:]) for f in findings_so_far
                       if re.fullmatch(r'D\d+', f.get('id', '')) and f.get('block') != block] or [0])
    texts, heads, cards, ids = {}, {}, [], {}

    def text_of(page, rev):
        if rev not in texts:
            title, text = wiki.at(rev)
            if title != page:
                raise Refused(f'revision {rev} is of {title}, not {page}')
            texts[rev] = fold(text)
        return texts[rev]

    def head(repo):
        if repo not in heads:
            heads[repo] = repos.head(repo)
        return heads[repo]

    revs = {p['page']: int(p['rev']) for p in run.get('pages', [])}
    for f in run.get('findings', []):
        fid = f'D{next_id}'
        next_id += 1
        name = f"{fid} ({f.get('title', '')[:40]})"
        if f.get('page') not in revs:
            raise Refused(f'{name}: its page is not among this run\'s pages')
        if f.get('pick') not in PICKS:
            raise Refused(f'{name}: pick is one of {", ".join(PICKS)}')
        says = re.sub(r'\s+', ' ', f.get('says', '')).strip()
        if not says or says not in text_of(f['page'], revs[f['page']]):
            raise Refused(f'{name}: the page does not say that at revision {revs[f["page"]]}: {says[:80]!r}')
        fields = {'id': fid, 'title': prose('title', f.get('title'), name), 'page': f['page'], 'rev': revs[f['page']],
                  'section': f.get('section', ''), 'says': f'<nowiki>{escape(says)}</nowiki>'}
        if f.get('repo'):
            m = re.fullmatch(r'(\d+)(?:-(\d+))?', str(f.get('lines', '')))
            if not m:
                raise Refused(f'{name}: lines is a number or a range, as 320-331')
            first, last = int(m.group(1)), int(m.group(2) or m.group(1))
            commit = head(f['repo'])
            shown = repos.lines(f['repo'], commit, f['path'], first, last)
            fields.update(repo=f['repo'], commit=commit, path=f['path'], lines=f'{first}-{last}',
                          where=f'{f["repo"]} <code>{f["path"]}</code>, lines {first} to {last}, at <code>{commit[:8]}</code>',
                          link=f'{GITHUB}/{f["repo"]}/blob/{commit}/{urllib.parse.quote(f["path"])}#L{first}-L{last}',
                          shows=f'{PRE}\n{escape(shown)}\n</pre>')
        elif f.get('url'):
            if not f['url'].startswith('https://'):
                raise Refused(f'{name}: only an https address is fetched')
            body = fetch(f['url']).split('\n')
            if f.get('grep'):
                body = [line for line in body if re.search(f['grep'], line)]
            if not body:
                raise Refused(f'{name}: {f["url"]} answered nothing that matches')
            fields.update(url=f['url'], where=f'what this address answered at block {block:,}', link=f['url'],
                          shows=PRE + '\n' + escape('\n'.join(line[:300] for line in body[:MAX_LINES])) + '\n</pre>')
        else:
            raise Refused(f'{name}: a finding shows a file\'s lines (repo, path, lines) or an address (url)')
        fields.update(why=prose('why', f.get('why'), name), pick=f['pick'], fix=prose('fix', f.get('fix'), name))
        if f.get('done'):
            if f['pick'] != 'doc':
                raise Refused(f'{name}: only a "doc" pick is fixed in the run that found it; '
                              f'"{f["pick"]}" waits for a person')
            fields['done'] = prose('done', f['done'], name)
        cards.append(call('Docs finding', fields))
        ids.setdefault(f['page'], []).append(fid)

    lines = [f"''The docs sweep's run at block {block:,}, by [[User:Re|re]]. How to read it, and how to answer, is on "
             f"[[Cryptograss:Docs sweep]]; every open finding is on [[{BOARD}]].''", '']
    for p in run.get('pages', []):
        kind = p.get('kind', 'doc')
        if kind not in ('doc', 'record'):
            raise Refused(f"{p['page']}: kind is doc or record")
        text_of(p['page'], int(p['rev']))
        sources = [s for s in p.get('sources', [])]
        named = sorted({s.partition(':')[0] for s in sources})
        fields = {'page': p['page'], 'rev': int(p['rev']), 'kind': kind, 'at': at, 'sources': '; '.join(sources),
                  'commits': '; '.join(f'{r}@{head(r)}' for r in named),
                  'against': ', '.join(f'{r} at <code>{head(r)[:8]}</code>' for r in named),
                  'findings': ', '.join(ids.get(p['page'], [])) or '0', 'note': prose('note', p.get('note'), p['page'])}
        lines += [call('Docs swept', fields), '']
    return '\n'.join(lines + ['\n\n'.join(cards)]).rstrip() + '\n'


# --- rechecking what is open ---------------------------------------------------------------

def quoted(finding):
    """The page's words a card holds, as they were quoted."""
    says = re.sub(r'^<nowiki>|</nowiki>$', '', finding.get('says', '').strip())
    return re.sub(r'\s+', ' ', unescape(says)).strip()


def shown(finding):
    """The file's lines a card holds, as they were copied."""
    body = unescape(finding.get('shows', ''))
    body = body[body.find('>') + 1:] if body.startswith('<pre') else body
    return body.rsplit('</pre>', 1)[0].strip('\n')


def recheck(findings, wiki, repos):
    """[(finding, state, says)] for each finding waiting for a decision: 'moot' (the page no longer says it),
    'moved' (the lines it showed aren't in the file now) or 'stands'. One decided already is left out: its page
    changing is the decision being carried out. Pages are read once each."""
    out, pages = [], {}
    for f in findings:
        if not is_waiting(f):
            continue
        if f['page'] not in pages:
            rev, text = wiki.now(f['page'])
            pages[f['page']] = (rev, fold(text))
        rev, text = pages[f['page']]
        if quoted(f) not in text:
            out.append((f, 'moot', f'the page no longer says it (revision {rev})' if rev else 'the page is gone'))
            continue
        if f.get('repo') and f.get('path'):
            try:
                now = repos.git(f['repo'], 'show', f"{repos.ref(f['repo'])}:{f['path']}")
            except Refused as e:
                out.append((f, 'moved', str(e)))
                continue
            if shown(f) not in now:
                out.append((f, 'moved', f"its lines are no longer in {f['path']} as they were; read it again"))
                continue
        out.append((f, 'stands', 'both sides as they were'))
    return out


# --- the board ---------------------------------------------------------------------------

def cell(text):
    return re.sub(r'\s+', ' ', str(text)).replace('|', '{{!}}')


def card(finding):
    """A finding's card again, as its run's page has it, for the board."""
    return call('Docs finding', {k: v for k, v in finding.items() if k not in ('run', 'block')})


def board(ordered, swept, findings, docs, top=15, per_run=3, ceiling=CEILING):
    waiting = [f for f in findings if is_waiting(f)]
    decided = [f for f in findings if is_open(f) and not is_waiting(f)]
    read = sum(1 for p in docs if p['title'] in swept)
    full = len(waiting) >= ceiling
    out = [f"''Made by <code>docs_sweep.py board</code> from the runs' pages, and made again each run; how it all works is on "
           f"[[Cryptograss:Docs sweep]]. Don't edit this page: answer a finding in #docs-tests-qa by its number, or write "
           f"<code>decision=</code> on its card on its own run's page.''", '',
           f"'''{len(waiting)} waiting for a decision''', of at most {ceiling}"
           + (": '''the ceiling is reached, so runs read no new page until some are answered.'''" if full else
              f"; at {ceiling}, runs stop reading new pages.")
           + f" {read} of {len(docs)} pages have been read at least once; at {per_run} a run, a full round is about "
           f"{max(1, -(-len(docs) // per_run))} runs.", '',
           '== Waiting for a decision ==']
    if waiting:
        out += ['Oldest first. Each says "doc", "system", "both" or "leave".', '']
        for f in waiting:
            out += [f"From [[{f['run']}#{f['id']}|the run at block {block_of(f['run']):,}]]:", card(f), '']
    else:
        out += ['None.', '']
    out += ['== Decided, waiting on re ==']
    if decided:
        out += ['{| class="wikitable sortable"', '! Finding !! Page !! What !! Decision']
        for f in decided:
            out += ['|-', f"| [[{f['run']}#{f['id']}|{f['id']}]] || [[:{f['page']}]] || {cell(f.get('title', ''))} || "
                          f"{cell(f.get('decision', ''))}"]
        out += ['|}']
    else:
        out += ['None.']
    out += ['', '== Next to be read ==', '{| class="wikitable"', '! Page !! Tier !! Score !! Why']
    for q in ordered[:top]:
        out += ['|-', f"| [[:{q['title']}]] || {q['tier']} || {q['score']} || {cell('; '.join(q['why']))}"]
    out += ['|}', '', '== Runs ==']
    runs = sorted({s['run'] for s in swept.values()} | {f['run'] for f in findings}, key=block_of, reverse=True)
    out += [f'* [[{r}|block {block_of(r):,}]]' for r in runs] or ['None yet.']
    return '\n'.join(out) + '\n'


# --- the command line --------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('command', choices=('next', 'queue', 'page', 'recheck', 'board'))
    parser.add_argument('run', nargs='?', help='for page: the run, as JSON')
    parser.add_argument('--wiki', default=WIKI)
    parser.add_argument('--repos', default='/home/re/workspace', help='where the clones are')
    parser.add_argument('--pages', type=int, default=3)
    parser.add_argument('--bytes', type=int, default=24000)
    parser.add_argument('--top', type=int, default=20)
    parser.add_argument('--ceiling', type=int, default=CEILING, help='decisions waiting before a run reads no new page')
    args = parser.parse_args(argv)
    wiki, repos = Wiki(args.wiki), Repos(args.repos)
    try:
        swept, findings = records(wiki.runs())
        if args.command == 'page':
            if not args.run:
                parser.error('page needs the run, as JSON')
            print(run_page(json.loads(Path(args.run).read_text()), wiki, repos, findings), end='')
            return 0
        if args.command == 'recheck':
            checked = recheck(findings, wiki, repos)
            for f, state, says in checked:
                print(f"{f['id']:>5}  {state:6}  {f['page']}: {says}")
            if not checked:
                print('nothing waits for a decision')
            return 0
        waiting, full = at_ceiling(findings, args.ceiling)
        if args.command == 'next' and full:
            print(f'ceiling: {waiting} findings wait for a decision, at most {args.ceiling}. Read no new page this run: '
                  f'recheck the open ones, and remind a person that they wait.')
            return 0
        pages = wiki.pages()
        ordered = queue(pages, swept, findings, repos, time.time())
        if args.command == 'board':
            print(board(ordered, swept, findings, [p for p in pages if is_doc(p)
                                                    and (swept.get(p['title']) or {}).get('kind') != 'record'],
                        per_run=args.pages, ceiling=args.ceiling), end='')
            return 0
        for q in (take(ordered, args.pages, args.bytes) if args.command == 'next' else ordered[:args.top]):
            print(f"{q['score']:6.1f}  tier {q['tier']}  {q['length']:6d} bytes  rev {q['rev']}  {q['title']}\n"
                  f"        {'; '.join(q['why'])}")
        return 0
    except Refused as e:
        print(f'refused: {e}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
