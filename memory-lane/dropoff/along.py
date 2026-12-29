"""How a dropped link becomes a draft on PickiPedia, one step at a time.

    asked     waiting its turn: delivery-kid is given AT_ONCE links at a time
    fetching  delivery-kid is pulling it with yt-dlp (its POST /draft-content/from-url)
    laptop    the site won't hand it to a server (YouTube, mostly: "Sign in to confirm you're not a bot"): its person's
              own computer fetches it and sends it to delivery-kid (`magenta.sh drop-off`, tools/mood_dropoff.py)
    here      its bytes are on delivery-kid; what it is has yet to be read
    read      its card waits for its person
    filed     they've said what it is: its ReleaseDraft page is on PickiPedia. Finalizing is done there, by whoever
              has the wiki's right to: magenta holds no key that could (services/delivery_kid.py)
    out       finalized: it has a Release

A step is taken by whoever comes first: the page, while it's open, or the minute's job (run_due_tasks), so nothing
waits on a tab. A drop being moved is held (busy_until), so no two of them take the same step."""

import json
import logging
import time
from datetime import date, datetime, timedelta, timezone as tz

import requests
from django.db.models import F, Q
from django.utils import timezone

from conversations.services import delivery_kid
from conversations.services.wiki_upload import UploadError

from . import links, reading, shows
from .models import Drop

log = logging.getLogger(__name__)

AT_ONCE = 2                                   # links delivery-kid pulls at a time, everybody's together
HOLD = timedelta(seconds=90)                  # longer than any one step
LOOK_EVERY = timedelta(seconds=4)             # how often delivery-kid is asked about one it's fetching
LOOK_FILED = timedelta(minutes=5)             # and about one that waits to be finalized
TRY_AGAIN = timedelta(seconds=30)             # and tried again when it couldn't be reached
GIVE_UP = timedelta(minutes=65)               # just past delivery-kid's own limit on a fetch
WANTS_A_PERSON = ('sign in', 'log in', 'logged-in', 'logged in', 'login', 'cookies', 'not a bot', 'http error 403',
                  'http error 429', 'impersonat')
LAPTOP_NOTE = "This site won't hand it to a server. Your own computer can fetch it."
SEVERAL_NOTE = 'A list of videos: your computer looks up what is in it.'


class Trouble(Exception):
    """delivery-kid or PickiPedia said no, in words for the person."""


def _dk(method, path, drop, **kw):
    headers = {**delivery_kid.token_headers(drop.wiki_name), **kw.pop('headers', {})}
    try:
        answer = requests.request(method, f'{delivery_kid.base_url()}/draft-content{path}', headers=headers,
                                  timeout=30, **kw)
    except requests.RequestException as e:
        raise Trouble(f"delivery-kid couldn't be reached ({e.__class__.__name__})") from e
    try:
        body = answer.json()
    except ValueError:
        body = {}
    if answer.status_code >= 400:
        detail = body.get('detail') if isinstance(body, dict) else ''
        detail = detail.get('error') if isinstance(detail, dict) else detail
        raise Trouble(f'delivery-kid: {detail or answer.status_code}')
    return body


def drop_off(text, by, wiki_name):
    """Take the links in what was pasted: (drops made, links this person has here already)."""
    found, words = links.split(text)
    mine = Drop.objects.filter(by=by).exclude(state__in=[Drop.LEFT, Drop.FAILED])
    had = set(mine.filter(url__in=found).values_list('url', flat=True))
    return [_new(url, by, wiki_name, words) for url in found if url not in had], [u for u in found if u in had]


def _new(url, by, wiki_name, words, source=None):
    many = links.several(url)
    laptop = many or links.is_youtube(url)
    return Drop.objects.create(url=url, by=by, wiki_name=wiki_name, words=words, several=many, source=source or {},
                               state=Drop.LAPTOP if laptop else Drop.ASKED,
                               note=SEVERAL_NOTE if many else LAPTOP_NOTE if laptop else '')


def begin(drop):
    """A draft on delivery-kid for its bytes, unless it has one."""
    if not drop.draft:
        drop.draft = str(_dk('POST', '/init', drop)['draft_id'])
        drop.save(update_fields=['draft', 'updated_at'])
    return drop.draft


def _ask(drop):
    if Drop.objects.filter(state=Drop.FETCHING).count() >= AT_ONCE:
        return
    begin(drop)
    _dk('POST', '/from-url', drop, headers={'X-Draft-Id': drop.draft}, json={'url': drop.url})
    drop.state, drop.asked_at, drop.percent, drop.note = Drop.FETCHING, timezone.now(), None, ''


def _percent(entries):
    import re
    for e in reversed(entries or []):
        m = re.search(r'([\d.]+)%', e.get('message') or '') if e.get('phase') == 'fetching' else None
        if m:
            return float(m.group(1))
    return None


def _look(drop):
    draft = _dk('GET', f'/{drop.draft}', drop)
    if draft.get('status') == 'uploaded' and draft.get('files'):
        arrived(drop, draft)
    elif draft.get('status') == 'upload_failed':
        why = next((e['error'] for e in reversed(draft.get('upload_log') or []) if e.get('error')), 'no reason given')
        if any(w in why.lower() for w in WANTS_A_PERSON):
            drop.state, drop.note = Drop.LAPTOP, LAPTOP_NOTE
        else:
            drop.state, drop.note = Drop.FAILED, why[-600:]
    elif drop.asked_at and timezone.now() - drop.asked_at > GIVE_UP:
        drop.state, drop.note = Drop.FAILED, 'delivery-kid never finished fetching it. Try it again.'
    else:
        drop.percent = _percent(draft.get('upload_log'))


def arrived(drop, draft, source=None):
    """Its bytes are on delivery-kid, by either road."""
    said = {k: v for k, v in (draft.get('metadata') or {}).items() if k.startswith('source_')}
    drop.source = {**drop.source, **said, **(source or {})}
    drop.source.setdefault('source_url', drop.url)
    drop.files = delivery_kid._files(draft)
    drop.state, drop.percent, drop.note = Drop.HERE, None, ''


def _read(drop):
    drop.card, drop.how, why = reading.read(drop.source, drop.words, drop.files)
    drop.state, drop.note = Drop.READ, (f"The small model didn't read this one ({why}), so the card is the source's own words."
                                        if why else '')


def _published(drop):
    draft = _dk('GET', f'/{drop.draft}', drop)
    if draft.get('final_cid'):
        drop.state, drop.cid = Drop.OUT, draft['final_cid']


STEPS = {Drop.ASKED: _ask, Drop.FETCHING: _look, Drop.HERE: _read, Drop.FILED: _published}


def step(drop):
    """Take one drop's next step. What goes wrong is written on it, and it stays where it was but for a refusal."""
    was = drop.state
    try:
        STEPS[was](drop)
    except Trouble as e:
        log.warning('dropoff: %s %s: %s', drop.pk, was, e)
        if was == Drop.ASKED and str(e).startswith('delivery-kid:'):
            drop.state = Drop.FAILED                       # it answered, and won't have this link
        drop.note = str(e)[:600]
    except Exception as e:  # noqa: BLE001 -- one bad drop mustn't hold up the rest, nor the minute's job
        log.exception('dropoff: %s %s', drop.pk, was)
        drop.state, drop.note = Drop.FAILED, f'Something broke here ({e.__class__.__name__}), not at its end.'
    drop.looked_at, drop.busy_until = timezone.now(), None
    drop.save()
    return drop.state != was


def move(by=None, most=10, seconds=50):
    """Take the steps that are due, oldest first: how many drops changed."""
    until, changed = time.monotonic() + seconds, 0
    for _ in range(most):
        if time.monotonic() > until:
            break
        now = timezone.now()
        due = Drop.objects.filter(Q(busy_until=None) | Q(busy_until__lt=now)).filter(
            Q(state=Drop.HERE) | Q(state=Drop.ASKED) & (Q(looked_at=None) | Q(looked_at__lt=now - TRY_AGAIN))
            | Q(state=Drop.FETCHING) & (Q(looked_at=None) | Q(looked_at__lt=now - LOOK_EVERY))
            | Q(state=Drop.FILED) & (Q(looked_at=None) | Q(looked_at__lt=now - LOOK_FILED)))
        if by:
            due = due.filter(by=by)
        if Drop.objects.filter(state=Drop.FETCHING).count() >= AT_ONCE:
            due = due.exclude(state=Drop.ASKED)
        drop = due.order_by(F('looked_at').asc(nulls_first=True), 'created_at').first()
        if drop is None:
            break
        # Held by a write that only one of two askers can make.
        if not Drop.objects.filter(pk=drop.pk, state=drop.state, busy_until=drop.busy_until).update(busy_until=now + HOLD):
            continue
        drop.refresh_from_db()
        changed += step(drop)
    return changed


# --- what its person says it is, and its page ---

# As Special:DeliverVideo reckons a day's block (ext.pickipediaReleases.deliverVideo.js), kept in step with it.
ANCHOR_BLOCK, ANCHOR_AT, SECONDS_PER_BLOCK = 25_000_000, 1777637363, 12.044


def block_of(day):
    """The block about noon (UTC) of a day, near enough to name the day."""
    noon = datetime(day.year, day.month, day.day, 12, tzinfo=tz.utc).timestamp()
    return ANCHOR_BLOCK + round((noon - ANCHOR_AT) / SECONDS_PER_BLOCK)


def said(post):
    """The card as the form has it: (card, what's wrong with it or '')."""
    show = shows.find(post.get('show'))
    names = [n.strip()[:100] for n in (post.get('performers') or '').replace('\n', ',').split(',')]
    card = {**{f: (post.get(f) or '').strip()[:4000] for f in ('title', 'description', 'venue', 'filmed_by', 'date')},
            'show': show['id'] if show else '', 'performers': list(dict.fromkeys(n for n in names if n))}
    card['title'] = card['title'][:200]
    if not card['title']:
        return card, 'It needs a title.'
    if post.get('show') and show is None:
        return {**card, 'show': post['show']}, "The list of nights couldn't be read just now, so nothing was filed. Try again in a minute."
    if card['date']:
        try:
            date.fromisoformat(card['date'])
        except ValueError:
            return card, f"'{card['date']}' isn't a day."
    return card, ''


def page_yaml(drop, commit='unknown', now_block=None):
    """Its ReleaseDraft page, in the shape Special:DeliverVideo writes, with the night, who filmed it and the link."""
    import yaml
    card, show = drop.card, shows.find(drop.card.get('show'))
    block = (show or {}).get('block') or (block_of(date.fromisoformat(card['date'])) if card.get('date') else None)
    content = {'title': card['title'], 'description': card.get('description') or '', 'file_type': '',
               'venue': card.get('venue') or '', 'performers': card.get('performers') or []}
    for key, value in (('show', card.get('show')), ('filmed_by', card.get('filmed_by')),
                       ('source_url', drop.source.get('source_url') or drop.url)):
        if value:
            content[key] = value
    return yaml.safe_dump({'draft_id': drop.draft, 'type': 'video', 'source': 'magenta-drop-off', 'commit': commit,
                           'uploader': drop.wiki_name, 'blockheight': block, 'upload_blockheight': now_block,
                           'content': content, 'files': drop.files},
                          sort_keys=False, allow_unicode=True, default_flow_style=False, width=1000)


def file(drop, bot=None):
    """Make its ReleaseDraft page, as its person has it. Trouble if PickiPedia won't."""
    from conversations.services import todo_ticks
    bot = bot or todo_ticks.Bot(purpose='the drop-off')
    title = f'ReleaseDraft:{drop.draft}'
    try:
        if not bot.login():
            raise Trouble("magenta's wiki bot couldn't sign in to PickiPedia")
        name = delivery_kid._a_person(bot, drop.wiki_name)
        draft = _dk('GET', f'/{drop.draft}', drop)
        text = page_yaml(drop, draft.get('commit') or 'unknown', delivery_kid._block_now())
        done = bot.edit(title, text, f'Video draft for [[User:{name}]], from the drop-off: {drop.url}'[:480])
    except UploadError as e:
        raise Trouble(str(e)) from e
    except (requests.RequestException, KeyError, ValueError) as e:
        raise Trouble(f"PickiPedia couldn't be reached ({e.__class__.__name__})") from e
    error = done.get('error') or {}
    if (done.get('edit') or {}).get('result') != 'Success' and error.get('code') != 'articleexists':
        raise Trouble(f"PickiPedia didn't take the page: {error.get('info') or json.dumps(done)[:200]}")
    drop.state, drop.note, drop.looked_at = Drop.FILED, '', None
    drop.save()
    return title


def leave(drop):
    """Not this one: its bytes go from delivery-kid, if any came."""
    if drop.draft and drop.state not in (Drop.FILED, Drop.OUT):
        try:
            _dk('DELETE', f'/{drop.draft}', drop)
        except Trouble as e:
            log.warning('dropoff: %s: its draft stays on delivery-kid: %s', drop.pk, e)
    drop.state, drop.note, drop.draft = Drop.LEFT, '', ''
    drop.save()


def again(drop):
    """Another go at one that didn't come, on a fresh draft."""
    drop.state, drop.note, drop.draft, drop.percent = Drop.ASKED, '', '', None
    if links.is_youtube(drop.url) or drop.several:
        drop.state, drop.note = Drop.LAPTOP, SEVERAL_NOTE if drop.several else LAPTOP_NOTE
    drop.save()
