"""Move Whirly's rows out of magenta's database into Whirly's own, then drop them from magenta's.

Run by maybelle's deploy after `migrate --database whirly`; safe to run again. What it does:

- Nothing, if magenta's database has no Whirly tables (moved already, or never there), or if
  settings name no 'whirly' database.
- If Whirly's own holds nothing but what its migrations seeded (the first people, and the first
  tags), it empties it and copies every row across, ids, times and all, then checks each table's count.
- If Whirly's own already holds the same counts (a run that stopped after copying), it goes on.
- Anything else (both hold different data) it refuses, and changes nothing: a person looks.
- Then it drops Whirly's tables from magenta's database, so magenta's dumps hold none of it.
  (Its rows in django_migrations stay: the router keeps Whirly's migrations off that database.)

An older Whirly table missing a newer column (magenta's database at an earlier migration) gets
that column's default. One with a column since dropped (a venue's town, before 16 Dec 2026) has
what was in it folded into the row's notes (whirly/folding.py), as migration 0006 does.
"""

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.core.management.color import no_style
from django.db import connections, transaction

from whirly.folding import GONE, fold
from whirly.routers import ALIAS, has_own

SOURCE = 'default'
SEEDED_BY = 'magent'
# What whirly/migrations/0009_tags_media.py puts in a database when it migrates: a fresh Whirly's own
# holds these, so they are not a sign that a person has been there. test_own_db holds this to that list.
SEEDED_TAGS = frozenset({'talent-buyer', 'radio-dj', 'podcast-host'})


def whirly_models():
    """Every table of Whirly's, the many-to-many ones last."""
    config = apps.get_app_config('whirly')
    own = list(config.get_models())
    through = [m for m in config.get_models(include_auto_created=True) if m not in own]
    return own + through


def tables_in(alias):
    with connections[alias].cursor() as cursor:
        return set(connections[alias].introspection.table_names(cursor))


def count(alias, table):
    conn = connections[alias]
    with conn.cursor() as cursor:
        cursor.execute(f'SELECT COUNT(*) FROM {conn.ops.quote_name(table)}')
        return cursor.fetchone()[0]


class Command(BaseCommand):
    help = "Move Whirly's rows from magenta's database to Whirly's own, then drop them from magenta's."

    def handle(self, *args, **options):
        if not has_own():
            self.stdout.write('No whirly database in settings: nothing to move.')
            return
        models = whirly_models()
        there = tables_in(SOURCE)
        old = [m for m in models if m._meta.db_table in there]
        if not old:
            self.stdout.write("magenta's database has no Whirly tables: nothing to move.")
            return
        missing = [m._meta.db_table for m in models if m._meta.db_table not in tables_in(ALIAS)]
        if missing:
            raise CommandError(f"Whirly's database lacks {', '.join(missing)}: run migrate --database whirly first.")

        source = {m._meta.db_table: count(SOURCE, m._meta.db_table) for m in old}
        target = {m._meta.db_table: count(ALIAS, m._meta.db_table) for m in models}
        if all(target.get(t) == n for t, n in source.items()) and sum(source.values()) > 0:
            self.stdout.write('Copied already (the counts match); dropping the old tables.')
        elif self._fresh(models, target):
            self._copy(models, old)
            after = {m._meta.db_table: count(ALIAS, m._meta.db_table) for m in old}
            wrong = {t: (n, after[t]) for t, n in source.items() if after[t] != n}
            if wrong:
                raise CommandError(f'Counts differ after copying (magenta, whirly): {wrong}. Nothing dropped.')
            self.stdout.write(f'Copied {sum(source.values())} rows in {len(old)} tables.')
        else:
            raise CommandError("Both databases hold Whirly rows, and they differ. Nothing changed: a person looks.")
        self._drop(old)

    def _fresh(self, models, target):
        """Whirly's own holds only what its migrations seeded: the first people, and the first tags."""
        from whirly.models import Access, Tag
        for m in models:
            n = target[m._meta.db_table]
            if m is Access:
                if Access.objects.using(ALIAS).exclude(by=SEEDED_BY).exists():
                    return False
            elif m is Tag:
                if set(Tag.objects.using(ALIAS).values_list('name', flat=True)) - SEEDED_TAGS:
                    return False
            elif n:
                return False
        return True

    def _copy(self, models, old):
        src = connections[SOURCE]
        with transaction.atomic(using=ALIAS):
            for m in reversed(models):
                m._base_manager.using(ALIAS).all().delete()
            for m in old:
                with src.cursor() as cursor:
                    have = {c.name for c in src.introspection.get_table_description(cursor, m._meta.db_table)}
                fields = [f for f in m._meta.concrete_fields if f.column in have]
                lacking = [f for f in m._meta.concrete_fields if f.column not in have]
                rows = list(m._base_manager.using(SOURCE).only(*[f.name for f in fields]).order_by('pk'))
                for row in rows:
                    for f in lacking:
                        setattr(row, f.attname, f.get_default())
                self._fold(m, have, rows)
                stamps = [f for f in m._meta.concrete_fields if getattr(f, 'auto_now', False) or getattr(f, 'auto_now_add', False)]
                kept = [(f, f.auto_now, f.auto_now_add) for f in stamps]
                try:
                    for f in stamps:            # keep the times they were made, not now
                        f.auto_now = f.auto_now_add = False
                    m._base_manager.using(ALIAS).bulk_create(rows, batch_size=500)
                finally:
                    for f, now, add in kept:
                        f.auto_now, f.auto_now_add = now, add
            sql = connections[ALIAS].ops.sequence_reset_sql(no_style(), models)
            with connections[ALIAS].cursor() as cursor:
                for statement in sql:
                    cursor.execute(statement)
            self._reseed_tags(old)

    def _reseed_tags(self, old):
        """A source older than migration 0009 has no tag tables: its tags went with the delete above,
        and nothing in the source can bring them back. Put back what 0009 seeds, so a move from a
        pre-0009 magenta's database doesn't quietly leave Whirly with no tags at all."""
        from whirly.models import Contact, Tag
        tables = {m._meta.db_table for m in old}
        if Tag._meta.db_table in tables:
            return
        add_to_contacts = Contact.tags.through._meta.db_table not in tables
        tags = {name: Tag.objects.using(ALIAS).get_or_create(name=name)[0] for name in sorted(SEEDED_TAGS)}
        if add_to_contacts:                 # as 0009 does: the booking sheet's tag on everyone
            for contact in Contact._base_manager.using(ALIAS).all():
                Contact.tags.through.objects.using(ALIAS).get_or_create(contact=contact, tag=tags['talent-buyer'])

    def _fold(self, model, have, rows):
        """Columns the old table has and Whirly no longer keeps: into each row's notes, not lost."""
        table = model._meta.db_table
        template, columns = GONE.get(table, ('', {}))
        columns = {c: p for c, p in columns.items() if c in have}
        if not columns:
            return
        conn = connections[SOURCE]
        q = conn.ops.quote_name
        with conn.cursor() as cursor:
            cursor.execute(f'SELECT {q("id")}, {", ".join(q(c) for c in columns)} FROM {q(table)}')
            gone = {r[0]: dict(zip(columns.values(), r[1:])) for r in cursor.fetchall()}
        seen = set()
        for row in rows:
            values = gone.get(row.pk, {})
            row.notes = fold(row.notes, template, values)
            if table == 'whirly_venue':          # two rooms the town alone told apart
                if (row.name.lower(), row.scene_id) in seen and values.get('city'):
                    row.name = f"{row.name} ({values['city']})"[:200]
                seen.add((row.name.lower(), row.scene_id))

    def _drop(self, old):
        conn = connections[SOURCE]
        cascade = ' CASCADE' if conn.vendor == 'postgresql' else ''
        with transaction.atomic(using=SOURCE), conn.cursor() as cursor:
            for m in reversed(old):
                cursor.execute(f'DROP TABLE IF EXISTS {conn.ops.quote_name(m._meta.db_table)}{cascade}')
        self.stdout.write(f"Dropped {len(old)} Whirly tables from magenta's database.")
