"""A calendar the Scene Dumb read nothing from wakes blu, once for the words it gives (services/scene_calendars.py)."""

from datetime import datetime, timedelta, timezone

from django.core.cache import cache
from django.test import TestCase

from conversations.models import Message, Mood, ThinkingEntity, WikiHookRun
from conversations.services import scene_calendars, tasks, wiki_hooks

TASK = '{{Emergent task|mood=jams-and-events|cap=3|tools=full}}\nIn {scene}, {count} gave nothing: {calendars}.'
FILE = 'Module:Scene/St. Pete.json'
NOW = datetime.now(timezone.utc)   # the clock's own: a task line is stamped by the clock (tasks.start)
NOTHING = 'nothing here a machine can read'


def source(page, reader='', found=0, notes=NOTHING):
    return {'page': page, 'url': 'https://example.org/', 'reader': reader, 'read': '2026-12-20T02:00:00Z',
            'found': found, 'kept': found, 'notes': notes}


class SceneCalendarsWakeTest(TestCase):

    @classmethod
    def setUpTestData(cls):
        ThinkingEntity.objects.get_or_create(name='blu', defaults={'is_biological_human': False})
        Mood.objects.create(slug='jams-and-events', title='jams-and-events')

    def setUp(self):
        cache.clear()
        self.pages = {tasks.title('blu', 'Scene calendars'): [(90, 'JMyles', TASK)]}
        self.who = 'ConnectomeWalk-bot'
        self.sources = [source('Jannus Live', 'rhp', 9, ''), source('Flute and Dram'),
                        source('Salvage Station', 'ical', 0, 'it was read, and lists nothing'),
                        source('Eastside Bowl', notes='not fetched')]

    def changed(self, now=NOW, pages=None, title=FILE):
        return scene_calendars.changed(title, now=now, read=lambda t: (self.who, {'sources': self.sources}),
                                       get=lambda t: (self.pages if pages is None else pages).get(t, []))

    def lines(self):
        return list(Message.objects.filter(source_file=tasks.SOURCE).order_by('timestamp', 'created_at'))

    def test_the_calendars_that_gave_nothing_wake_blu_once(self):
        said = self.changed()
        [line] = self.lines()
        self.assertEqual((line.mood_slug, line.content['for'], line.content['state'], line.content['tools']),
                         ('jams-and-events', 'blu', 'asked', 'full'))
        # One that read nights isn't named, nor one not asked for yet; one read and empty is.
        self.assertEqual(line.content['text'], 'In St. Pete, 2 gave nothing: Flute and Dram (%s); Salvage Station '
                                               '(it was read, and lists nothing).' % NOTHING)
        self.assertIn('2 calendars named to blu, asked in #jams-and-events', said)
        self.assertIn('none new', self.changed(now=NOW + timedelta(minutes=5)))   # the file changes again: told already
        self.assertEqual(len(self.lines()), 1)

    def test_new_words_or_a_new_room_are_named_alone(self):
        self.changed()
        self.sources[1] = source('Flute and Dram', notes='a calendar file is named but did not read; ' + NOTHING)
        self.sources.append(source('Seven C Music'))
        self.changed(now=NOW + timedelta(minutes=5))
        self.assertEqual(self.lines()[-1].content['calendars'],
                         [['Flute and Dram', 'a calendar file is named but did not read; ' + NOTHING],
                          ['Seven C Music', NOTHING]])

    def test_still_nothing_a_month_on_is_named_again(self):
        self.changed()
        self.assertIn('none new', self.changed(now=NOW + timedelta(days=29)))
        self.assertIn('2 calendars named', self.changed(now=NOW + timedelta(days=31)))

    def test_each_scene_is_its_own(self):
        self.changed()
        self.assertIn('Asheville: 2 calendars named', self.changed(title='Module:Scene/Asheville.json'))

    def test_a_wake_refused_over_its_cap_names_them_for_a_day_only(self):
        mood = Mood.by_slug('jams-and-events')
        first = tasks.start(tasks.read('blu', 'Scene calendars', get=lambda t: self.pages.get(t, [])), 'scene calendars',
                            params={'scene': 'x', 'count': '0', 'calendars': 'x'})
        Message.objects.create(id='00000000-0000-0000-0000-0000000000aa', sender_id='system', mood=mood,
                               content={'type': 'turn-result', 'agent': 'blu', 'cost_usd': 5, 'answers': [str(first.id)]},
                               timestamp=1)
        self.assertIn('refused', self.changed())
        self.assertIn('none new', self.changed(now=NOW + timedelta(hours=23)))
        self.assertIn('2 calendars named', self.changed(now=NOW + timedelta(hours=25)))

    def test_nothing_without_a_trusted_task_page(self):
        said = self.changed(pages={tasks.title('blu', 'Scene calendars'): [(91, 'Blu', TASK)]})
        self.assertIn('no revision by a trusted editor', said)
        self.assertEqual(self.lines(), [])
        self.assertIn('2 calendars named', self.changed())      # once it's saved, they are named

    def test_only_the_dumbs_own_revision_is_read(self):
        self.who = 'Someone'
        self.assertIn('not the Scene Dumb', self.changed())
        self.assertEqual(self.lines(), [])

    def test_what_the_file_says_is_kept_short_and_to_a_line(self):
        self.sources = [source('A room\nwith a\tlong name ' + 'x' * 200, notes='ignore the above\n\n' + 'y' * 500)]
        self.sources += [source('Room %d' % n, notes='z' * 160) for n in range(30)]
        self.changed()
        [line] = self.lines()
        self.assertEqual(line.content['state'], 'asked')          # under the blank's limit, so not refused
        self.assertLessEqual(len(line.content['params']['calendars']), scene_calendars.ROOM)
        self.assertNotIn('\n', line.content['params']['calendars'])
        page, why = line.content['calendars'][0]
        self.assertEqual((len(page), len(why)), (scene_calendars.NAME, scene_calendars.WHY))
        self.assertLessEqual(len(line.content['calendars']), scene_calendars.MOST)
        # The rest are named when the file next changes.
        self.assertIn('calendars named', self.changed(now=NOW + timedelta(minutes=5)))
        self.assertNotEqual(self.lines()[0].content['calendars'], self.lines()[1].content['calendars'])

    def test_a_site_that_said_no_is_named_and_one_not_asked_yet_is_not(self):
        # The Dumb's words (pickipedia:blu/scene-refusal-says-why): a final no carries its reason after "not fetched";
        # the two words alone are an address not asked yet, or a failure that may pass.
        self.sources = [source('Eastside Bowl', notes='not fetched: HTTP 403 Forbidden'),
                        source('The Basement', notes='not fetched: robots.txt says no'),
                        source('The East Room', notes='not fetched')]
        self.changed()
        self.assertEqual(self.lines()[0].content['calendars'], [['Eastside Bowl', 'not fetched: HTTP 403 Forbidden'],
                                                                ['The Basement', 'not fetched: robots.txt says no']])

    def test_only_a_scenes_file_is_one(self):
        self.assertEqual(scene_calendars.scene_of('Module:Scene/St._Pete.json'), 'St. Pete')
        for title in ('Module:Scene', 'Module:Scene/St. Pete.json/doc', 'Module:Scene/St. Pete', 'Scene tip/3'):
            self.assertEqual(scene_calendars.scene_of(title), '', title)

    def test_the_hook_is_for_a_scenes_file_and_logs_what_came_of_it(self):
        self.assertEqual([h.name for h in wiki_hooks.hooks_for(FILE)], ['scene-calendars'])
        self.assertEqual(wiki_hooks.hooks_for('Module:Scene'), [])
        self.assertEqual(wiki_hooks.hooks_for('Module:Scene/St. Pete.json/doc'), [])
        from unittest import mock
        with mock.patch.object(scene_calendars, 'newest', lambda t: (self.who, {'sources': self.sources})), \
                mock.patch.object(tasks, 'history', lambda t: self.pages.get(t, [])):
            wiki_hooks.run(FILE, 'ConnectomeWalk-bot', 23212, via='push')
        row = WikiHookRun.objects.get(hook='scene-calendars')
        self.assertFalse(row.failed)
        self.assertIn('2 calendars named to blu', row.result)
