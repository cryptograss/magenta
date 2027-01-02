"""The public reading: what's pasted into Whirly's front page with the rocker at "public" is read by an emergent,
in a Mood, on the record (Justin, #interfaces.other-web, 19 Dec 2026: "If you rock it to public, then it gets
read by you (using a model which can be defined in whirly settings, and instructions taken from a page in the
Instructions namespace)").

Asked, it is a task line in the Mood (conversations/services/tasks.py), which wakes the emergent there as any task
of its does: with the model and effort Whirly's settings name, and for its words the instructions page (its
newest revision by a trusted editor, as a task's shared instructions are read), then what was pasted, then how
to answer. The emergent can open the websites named, which the private reading can't.

Its answer is a block in its reply there:

    ```whirly
    {"intake": 12, "contacts": [{"name": "...", ...}], "shows": [{"venue": "...", ...}], "places": [], "note": "..."}
    ```

read when the reply lands (signals.py), cleaned as the private reading's answer is (reading.proposals), and kept
on the Intake as proposals. Nothing an emergent writes becomes a contact or a show by itself: a person opens the
intake, looks each proposal over, and saves it. Only the emergent that was asked may answer, only in the Mood it
was asked in, and only once.

Its tools: full if the person who pasted is signed in with an SSH key, as a mention of theirs in a Mood would
wake it; look-only otherwise.
"""

import json
import logging
import re
from datetime import datetime, timezone

from . import prefs, reading
from .models import Intake, Tag

logger = logging.getLogger(__name__)

TASK = 'Whirly'
MAX_PUBLIC = 12_000      # characters pasted in public: the task's whole prompt is capped at 20,000
_BLOCK = re.compile(r'^```whirly[ \t]*\n(.*?)\n```[ \t]*$', re.S | re.M)

ANSWER = """\
How to answer (Whirly reads this part of your reply by machine; the rest is for people):

```whirly
{{"intake": {pk}, "contacts": [...], "shows": [...], "places": [...], "events": [...], "note": "..."}}
```

{today} One block, of JSON. contacts: a card for each person (or place, where there's no person), each key but the
lists a string, '' when unknown: {contact}
shows: a card for each place or event we might want to play, a wanted gig: {show}
places: a card for each place you found something out about that has no PickiPedia page (none for one that has; and
wherever you name a place with a page, name it as its page is titled): {place}
events: a card for each thing for our calendar that we wouldn't be playing (another act's show, a festival to go to;
in shows or here, never both): {event}
note: a sentence or two for whoever pasted it, on what you couldn't read or weren't sure of.
Tags we have: {tags}. Any list may be empty. These are proposals: a person looks each
over in Whirly before it is saved, and sees only what is in the block.
"""


def where(slug, by):
    """The Mood to read in: `slug`, or, when it is a thread not opened yet of a Mood that is (as
    jams-and-events.whirly-ingest), that thread, opened now, fresh, by whoever pasted (Justin, #interfaces.other-web,
    19 Dec 2026: "not a great pattern to just dump straight to that mood; we probably need a thread, like
    .whirly-ingest"). The slug as it was if neither is so: the task then says there is no such Mood."""
    from conversations.models import Mood, ThinkingEntity
    from conversations.views_auth import make_mood
    if Mood.by_slug(slug) is not None or '.' not in slug:
        return slug
    parent_slug, name = slug.rsplit('.', 1)
    parent, person = Mood.by_slug(parent_slug), ThinkingEntity.objects.filter(name=(by or '').lower()).first()
    if parent is None or parent.thread_of_id is not None or person is None or not name:  # threads go one deep
        return slug
    had = Mood.holder(name, thread_of=parent)
    if had is not None:                          # it is there by another slug (its name taken once, and renamed)
        return had.slug if isinstance(had, Mood) else slug
    thread = make_mood(name, 'What is pasted into Whirly in public, and what the emergent reading it finds there.',
                       parent, False, person)
    return thread.slug


def ask(intake, by, key_holder=False):
    """Ask the emergent to read a public intake: put its task line in the Mood. The intake is left 'asked', or
    'refused' with why in its note. Returns the intake."""
    from conversations.services import tasks
    agent, mood = prefs.get('reader'), where(prefs.get('reader_mood'), by)
    page = prefs.get('reader_instructions')
    intake.how, intake.mood = agent, mood
    try:
        revision, words = tasks.shared_body(page, tasks.history)
        tags = ', '.join(Tag.objects.values_list('name', flat=True)) or '(none yet)'
        prompt = '\n\n'.join([
            words,
            f"Intake {intake.pk}, pasted into Whirly by {by}, in public (so it is on the record here):",
            '<pasted>\n' + intake.text + '\n</pasted>',
            ANSWER.format(pk=intake.pk, contact=reading.CONTACT_WORDS.format(tags='the tags below'),
                          show=reading.SHOW_WORDS, place=reading.PLACE_WORDS, event=reading.EVENT_WORDS, tags=tags,
                          today=reading.TODAY.format(today=reading.today_in_words())),
        ])
        try:
            cap = float(prefs.get('reader_cap'))
        except ValueError:
            cap = None
        task = tasks.Task(agent=agent, name=TASK, title=page, revision=revision, editor='', prompt=prompt,
                          mood=mood, cap=cap, tools='full' if key_holder else 'look',
                          model=prefs.get('reader_model'), effort=prefs.get('reader_effort').lower())
        line = tasks.start(task, by=by)
    except tasks.Refused as e:
        intake.state, intake.note = Intake.REFUSED, str(e)
        intake.save()
        return intake
    except Exception as e:  # noqa: BLE001 -- PickiPedia away, mostly: say so, and keep what was pasted
        logger.warning('whirly: asking %s to read intake %s failed: %s', agent, intake.pk, e)
        intake.state, intake.note = Intake.REFUSED, f"couldn't read {page} from PickiPedia: {e.__class__.__name__}"
        intake.save()
        return intake
    content = line.content if isinstance(line.content, dict) else {}
    intake.line, intake.mood = str(line.id), line.mood.slug     # the Mood's name now, whatever name the setting used
    if content.get('state') == 'asked':
        intake.state, intake.note = Intake.ASKED, ''
    else:
        intake.state, intake.note = Intake.REFUSED, content.get('reason') or 'the task was refused'
    intake.save()
    return intake


def blocks(text):
    """The ```whirly blocks in a reply, each as the object it holds; one that isn't JSON, or isn't an object, is skipped."""
    out = []
    for found in _BLOCK.finditer(text or ''):
        try:
            answer = json.loads(found.group(1))
        except ValueError:
            continue
        if isinstance(answer, dict):
            out.append(answer)
    return out


def from_message(message):
    """An emergent's ```whirly block, kept on the intake it names as proposals: the intakes answered. Only from
    the emergent that was asked, in the Mood it was asked in, while the intake still waits."""
    from conversations.services.mood_view import prose
    if not message.mood_id or message.is_sidechain:
        return []
    text = prose(message.content) or ''
    if '```whirly' not in text:
        return []
    done = []
    for answer in blocks(text):
        try:
            pk = int(answer.get('intake'))
        except (TypeError, ValueError):
            continue
        intake = Intake.objects.filter(pk=pk, public=True, state=Intake.ASKED, how=message.sender_id).first()
        if intake is None or intake.mood != message.mood.slug:
            continue
        tags = set(Tag.objects.values_list('name', flat=True))
        intake.proposals = reading.proposals(answer, tags, new_tags=True)
        intake.note = (answer.get('note') if isinstance(answer.get('note'), str) else '').strip()[:4000]
        intake.state, intake.answered_at = Intake.ANSWERED, datetime.now(timezone.utc)
        intake.save()
        done.append(intake)
    return done
