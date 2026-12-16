from django.core.management.base import BaseCommand

from whirly.importing import column_map, import_contacts


class Command(BaseCommand):
    help = "Read a contact list (a spreadsheet exported as CSV) into Whirly. Try it with --dry-run first."

    def add_arguments(self, parser):
        parser.add_argument('csv_path')
        parser.add_argument('--dry-run', action='store_true', help='Say what it would do, and write nothing.')

    def handle(self, csv_path, dry_run=False, **options):
        with open(csv_path, encoding='utf-8-sig') as f:
            text = f.read()
        header = text.splitlines()[0] if text else ''
        import csv
        for column, field_name in column_map(next(csv.reader([header]), [])).items():
            self.stdout.write(f'  {column!r} → {field_name or "notes"}')
        report = import_contacts(text, dry_run=dry_run)
        self.stdout.write(('Would make: ' if dry_run else 'Done: ') + str(report))
