"""Whirly's models live in the 'whirly' database, when settings name one; nothing else does.

Without a 'whirly' alias (a settings module that sets DATABASES afresh, as CI's SQLite one does),
everything stays in 'default', as it was before Whirly had a database of its own.
"""

from django.conf import settings

ALIAS = 'whirly'
APP = 'whirly'


def has_own():
    return ALIAS in settings.DATABASES


class WhirlyRouter:
    def db_for_read(self, model, **hints):
        if model._meta.app_label == APP and has_own():
            instance = hints.get('instance')
            if instance is not None and instance._state.db:
                return instance._state.db          # a row read from elsewhere (the move) stays there
            return ALIAS
        return None

    db_for_write = db_for_read

    def allow_relation(self, a, b, **hints):
        if has_own() and (a._meta.app_label == APP) != (b._meta.app_label == APP):
            return False
        return None

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if not has_own():
            return None
        if app_label == APP:
            return db == ALIAS
        return False if db == ALIAS else None
