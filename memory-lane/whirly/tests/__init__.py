from django.conf import settings

# The databases Whirly's tests touch: magenta's, and Whirly's own where settings name one.
DATABASES = {'default'} | ({'whirly'} & set(settings.DATABASES))


def places(*facts):
    """A stand-in for what PickiPedia says (whirly.wiki.places), from (kind, title, facts) samples."""
    from unittest import mock
    from whirly import wiki
    found = {wiki._key(title): {'title': title, 'kind': kind, **f} for kind, title, f in facts}
    return mock.patch('whirly.wiki.places', return_value=found)
