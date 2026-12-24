"""Reading a contact list kept in a spreadsheet (exported as CSV) into Whirly.

Columns are matched by name, loosely: 'Name', 'Contact', 'Talent buyer' all mean the
contact's name; 'Venue', 'Club', 'Room' the venue; and so on (HEADERS below). A column
nobody recognises goes into the contact's notes as 'Column: value', so nothing in the
sheet is lost. A contact already here, by email, or else by name and phone, is added
to, not made twice. Running the same sheet again changes nothing.

A venue's town, state and website, and a scene's region, are public, and live on PickiPedia, not in
Whirly (Justin, 16 Dec 2026). A venue or scene with a PickiPedia page of the same title is linked to
it. One without gets a line in the report (for_pickipedia): its page's infobox, filled from the
sheet, ready to paste into the page. Those columns go nowhere else.
"""

import csv
import io
import re
from dataclasses import dataclass, field

from django.db import router, transaction

from .models import Contact, Scene, Tag, Venue, wiki_url

HEADERS = {
    'name': ['name', 'contact', 'contact name', 'full name', 'talent buyer', 'buyer', 'person', 'who'],
    'first_name': ['first name', 'first'],
    'last_name': ['last name', 'last', 'surname'],
    'role': ['role', 'title', 'position', 'job'],
    'organization': ['organization', 'organisation', 'company', 'org', 'promoter', 'agency'],
    'email': ['email', 'e-mail', 'email address', 'mail'],
    'phone': ['phone', 'phone number', 'cell', 'mobile', 'tel', 'telephone', 'number'],
    'venue': ['venue', 'club', 'room', 'bar', 'festival', 'event', 'venue name'],
    'city': ['city', 'town'],
    'region': ['state', 'region', 'province', 'country'],
    'scene': ['scene', 'market', 'area', 'metro'],
    'website': ['website', 'site', 'url', 'web'],
    'notes': ['notes', 'note', 'comments', 'comment'],
    'how_we_know_them': ['source', 'how we know them', 'met', 'introduced by', 'referral'],
}


def _key(header):
    return re.sub(r'[^a-z0-9]+', ' ', (header or '').lower()).strip()


def column_map(headers):
    """{column as written: field name or None}."""
    wanted = {_key(alias): field_name for field_name, aliases in HEADERS.items() for alias in aliases}
    return {h: wanted.get(_key(h)) for h in headers}


def _digits(phone):
    return re.sub(r'\D', '', phone or '')


@dataclass
class Report:
    rows: int = 0
    skipped: int = 0
    contacts_made: int = 0
    contacts_added_to: int = 0
    venues_made: int = 0
    scenes_made: int = 0
    unknown_columns: list = field(default_factory=list)
    for_pickipedia: list = field(default_factory=list)  # [{'name', 'kind', 'infobox', 'url'}], no page yet

    def wants_page(self, kind, name, values):
        if any(p['kind'] == kind and p['name'].lower() == name.lower() for p in self.for_pickipedia):
            return
        params = ''.join(f'\n|{k}={v}' for k, v in values.items() if v)
        self.for_pickipedia.append({
            'name': name, 'kind': kind,
            'infobox': '{{' + kind.capitalize() + params + ('\n' if params else '') + '}}',
            'url': wiki_url(name) + '?action=edit',
        })

    def __str__(self):
        unknown = f"; kept in notes: {', '.join(self.unknown_columns)}" if self.unknown_columns else ''
        return (f'{self.rows} rows: {self.contacts_made} contacts made, {self.contacts_added_to} added to, '
                f'{self.skipped} skipped (no name, email or phone); '
                f'{self.venues_made} venues and {self.scenes_made} scenes made{unknown}')


def _find_contact(name, email, phone):
    if email:
        found = Contact.objects.filter(email__iexact=email).first()
        if found:
            return found
    if name and phone:
        digits = _digits(phone)
        for c in Contact.objects.filter(name__iexact=name):
            if _digits(c.phone) == digits:
                return c
    if name and not email and not phone:
        return Contact.objects.filter(name__iexact=name, email='', phone='').first()
    return None


def _append(existing, addition):
    if not addition or addition in existing:
        return existing
    return f'{existing}\n{addition}' if existing else addition


def import_contacts(text, dry_run=False):
    """Read CSV text into Whirly. Returns a Report; with dry_run, writes nothing."""
    reader = csv.DictReader(io.StringIO(text.lstrip('﻿')))
    mapping = column_map(reader.fieldnames or [])
    report = Report(unknown_columns=[h for h, f in mapping.items() if f is None and h])

    db = router.db_for_write(Contact)          # Whirly's own database, where there is one
    with transaction.atomic(using=db):
        for raw in reader:
            report.rows += 1
            row = {}
            extra = []
            for header, value in raw.items():
                value = (value or '').strip()
                if not value or header is None:
                    continue
                name = mapping.get(header)
                if name:
                    row[name] = _append(row.get(name, ''), value) if name == 'notes' else value
                else:
                    extra.append(f'{header}: {value}')

            name = row.get('name') or ' '.join(p for p in [row.get('first_name'), row.get('last_name')] if p)
            email, phone = row.get('email', '').lower(), row.get('phone', '')
            if not (name or email or phone):
                report.skipped += 1
                continue
            name = name or email or phone

            scene, made = Scene.named(row.get('scene'))
            report.scenes_made += made
            if scene and not scene.wiki_title:
                report.wants_page('scene', scene.name, {'state': row.get('region', '')})
            venue, made = Venue.named(row.get('venue'), scene)
            report.venues_made += made
            if venue and not venue.wiki_title:
                report.wants_page('venue', venue.name, {
                    'city': row.get('city', ''), 'state': row.get('region', ''),
                    'scene': scene.wiki_title or scene.name if scene else '', 'website': row.get('website', '')})

            contact = _find_contact(name, email, phone)
            notes = '\n'.join(filter(None, [row.get('notes', '')] + extra))
            if contact is None:
                contact = Contact.objects.create(
                    name=name, email=email, phone=phone, notes=notes,
                    how_we_know_them=row.get('how_we_know_them', ''))
                report.contacts_made += 1
            else:
                for f in ['email', 'phone', 'how_we_know_them']:
                    if row.get(f) and not getattr(contact, f):
                        setattr(contact, f, email if f == 'email' else row[f])
                for line in notes.split('\n'):
                    contact.notes = _append(contact.notes, line)
                contact.save()
                report.contacts_added_to += 1
            contact.tags.add(*Tag.names(row.get('role')))
            work, made = Venue.named(row.get('organization'))
            report.venues_made += made
            for place in filter(None, [venue, work]):
                contact.venues.add(place)
            if scene:
                contact.scenes.add(scene)

        if dry_run:
            transaction.set_rollback(True, using=db)
    return report
