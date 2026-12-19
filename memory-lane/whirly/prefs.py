"""Whirly's own settings: what each is, and what it is until someone sets it (Justin, 19 Dec 2026: "a model which
can be defined in whirly settings"). Kept in Whirly's tables (models.Pref), set at /whirly/settings/."""

from .models import Pref

# key: (what it is when unset, its label, a word on it)
PREFS = {
    'reader': ('magent', 'Who reads what is pasted in public',
               'An emergent, by name. It is woken in the Mood below, as a task of its own.'),
    'reader_mood': ('jams-and-events.whirly-ingest', 'The Mood it reads in',
                    'What is pasted in public, and what the emergent makes of it, are on the record there. A thread '
                    'of a Mood that is there (as jams-and-events.whirly-ingest) is opened at the first reading.'),
    'reader_model': ('', 'The model it reads with',
                     "As a Mood's model setting is named: opus, sonnet, fable, haiku, or vendor/model. Blank: "
                     "whatever the emergent runs on in that Mood."),
    'reader_effort': ('', 'How hard it thinks', 'low, medium, high, xhigh or max. Blank: its effort in that Mood.'),
    'reader_instructions': ('Instructions:Whirly', 'Its instructions',
                            "A PickiPedia page, in the Instructions namespace. Only a revision by a trusted editor "
                            "is read, so an emergent can propose a change there but not set it going."),
    'reader_cap': ('5', 'The most it may spend reading in a day, in dollars', 'Past it, nothing more is asked.'),
    'artists': ('Justin Myles Holmes', 'The name on the poster',
                "The 'artists' line of a Show page made from here."),
    'show_prefix': ('JustinHolmes', "A Show page's title, before the block",
                    "As in 'Show:JustinHolmes-26985417'."),
}


def get(key):
    row = Pref.objects.filter(key=key).first()
    return row.value.strip() if row and row.value.strip() else PREFS[key][0]


def everything():
    """[(key, value, label, word, default)], in the order above."""
    set_ = {p.key: p.value.strip() for p in Pref.objects.all()}
    return [(key, set_.get(key, ''), label, word, default) for key, (default, label, word) in PREFS.items()]


def put(key, value, by=''):
    if key not in PREFS:
        raise KeyError(key)
    Pref.objects.update_or_create(key=key, defaults={'value': (value or '').strip(), 'by': by})
