"""A ```verify block: an item on the Mood's to-do list for each page it names, the link built from the title; and an
open verify item that can't tick itself for every page it asks for, marked (Justin, #ramp, 20 Dec 2026)."""

import uuid
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings

from conversations.models import Message, Mood, ThinkingEntity
from conversations.services import todo, todo_types, verify_block

BLOCK = ('Two pages to look at.\n\n```verify\n[[Cryptograss:Moods/Instructions]]: the to-do bullet names '
         'VersionControl:Todo/<slug>\nShow:JustinHolmes-26985417: the "Dee\'s" show, block projected\n```\n')
WIKI = 'https://pickipedia.xyz'


@override_settings(PICKIPEDIA_URL=WIKI)
class ParseTest(TestCase):

    def test_a_line_per_page(self):
        self.assertEqual(verify_block.parse(BLOCK), [
            {'title': 'Cryptograss:Moods/Instructions', 'what': 'the to-do bullet names VersionControl:Todo/<slug>',
             'who': 'justin'},
            {'title': 'Show:JustinHolmes-26985417', 'what': 'the "Dee\'s" show, block projected', 'who': 'justin'}])

    def test_who_and_the_same_page_twice(self):
        text = '```verify\nwho: re\nMain_Page: the lead\n[[Main Page|home]]: again\n```'
        self.assertEqual(verify_block.parse(text), [{'title': 'Main Page', 'what': 'the lead', 'who': 're'}])

    def test_a_line_without_what_changed_or_a_special_page_is_refused(self):
        text = '```verify\nCryptograss:Mood\nSpecial:VerifyBotEdits: all of them\nMain Page: the lead\n```'
        self.assertEqual([p['title'] for p in verify_block.parse(text)], ['Main Page'])
        self.assertEqual(verify_block.refused(text), ['Cryptograss:Mood', 'Special:VerifyBotEdits: all of them'])

    def test_a_block_quoted_in_four_backticks_is_not_read(self):
        self.assertEqual(verify_block.parse(f'How to write one:\n\n````text\n{BLOCK}````\n\nThat is all.'), [])
        self.assertEqual(verify_block.parse('Inline: ```` ```verify ```` is the fence.'), [])
        self.assertEqual(len(verify_block.parse(f'````text\nshown\n````\n{BLOCK}')), 2)

    def test_no_block_nothing(self):
        self.assertEqual(verify_block.parse('Verify Main Page: the lead'), [])

    def test_the_link_is_read_back_as_the_page(self):
        for title in ('Cryptograss:Moods/Instructions', "Show:Dee's Country Cocktail Lounge", 'A (b), c!'):
            self.assertEqual(todo_types.wiki_title(verify_block.link(title)), title)


@override_settings(PICKIPEDIA_URL=WIKI)
class ItemsTest(TestCase):

    def test_items_go_in_the_list_and_still_parse(self):
        page = '<todo>\n- task: "Merge magenta:magent/foo"\n  kind: merge\n</todo>\n'
        text, added = verify_block.with_items(page, verify_block.parse(BLOCK), '#m-abc')
        self.assertEqual(len(added), 2)
        items = todo.parse(text)
        self.assertEqual([i['kind'] for i in items], ['merge', 'verify', 'verify'])
        dee = items[2]
        self.assertEqual(dee['task'], 'Verify [[Show:JustinHolmes-26985417]]: the "Dee\'s" show, block projected')
        self.assertEqual(todo_types.wiki_title(dee['link']), 'Show:JustinHolmes-26985417')
        self.assertEqual((dee['who'], dee['said']), (['justin'], '#m-abc'))
        typed = todo_types.with_types(items)
        self.assertEqual([t['type'] for t in typed], ['merge', 'verify', 'verify'])
        self.assertFalse(any(t.get('verify_problem') for t in typed))

    def test_a_page_open_already_is_not_added_again(self):
        page, _ = verify_block.with_items('<todo>\n</todo>\n', verify_block.parse(BLOCK), '#m-abc')
        again, added = verify_block.with_items(page, verify_block.parse(BLOCK), '#m-def')
        self.assertEqual((again, added), (page, []))

    def test_no_list_yet(self):
        text, added = verify_block.with_items(None, verify_block.parse(BLOCK)[:1], '')
        self.assertTrue(text.startswith('<todo>\n- task: '))
        self.assertEqual(len(todo.parse(text)), 1)

    def test_a_link_in_what_changed_is_read_as_words(self):
        pages = [{'title': 'Cryptograss:Mood', 'what': 'the Todo section, as [[Cryptograss:Moods/Instructions|the bullet]] says',
                  'who': 'justin'}]
        [item] = todo_types.with_types(todo.parse(verify_block.with_items(None, pages, '')[0]))
        self.assertEqual(item['task'], 'Verify [[Cryptograss:Mood]]: the Todo section, as the bullet says')
        self.assertNotIn('verify_problem', item)

    def test_a_long_what_changed_goes_to_the_note(self):
        what = 'x' * 150
        [item] = todo.parse(verify_block.with_items(None, [{'title': 'Main Page', 'what': what, 'who': 'justin'}], '')[0])
        self.assertLessEqual(len(item['task']), len('Verify [[Main Page]]: ') + verify_block.WHAT_MAX)
        self.assertEqual(item['note'], what)


@override_settings(PICKIPEDIA_URL=WIKI)
class ProblemTest(TestCase):

    def problem(self, **item):
        return todo_types.verify_problem({'type': 'verify', 'task': 'Verify it', **item})

    def test_links_no_page(self):
        self.assertEqual(self.problem(link=''), 'links no page')
        self.assertEqual(self.problem(link=f'{WIKI}/wiki/Special:VerifyBotEdits'), 'links no page')
        self.assertEqual(self.problem(link='https://github.com/x/y/pull/1'), 'links no page')

    def test_names_more_than_one_page(self):
        self.assertEqual(self.problem(link=f'{WIKI}/wiki/Cryptograss:Mood',
                                      task='Verify [[Cryptograss:Mood]] and [[Cryptograss:Emergents/Index]]'),
                         'names more than one page')

    def test_one_page_named_and_linked_is_fine(self):
        self.assertEqual(self.problem(link=f'{WIKI}/wiki/Cryptograss:Moods/Instructions',
                                      task='Verify [[Cryptograss:Moods/Instructions|the bullet]]'), '')
        self.assertEqual(self.problem(link=f'{WIKI}/wiki/Main_Page', task='Verify [[main Page]]'), '')

    def test_only_open_verify_items(self):
        self.assertEqual(todo_types.verify_problem({'type': 'review', 'link': ''}), '')
        self.assertEqual(self.problem(link='', done=True), '')


@override_settings(PICKIPEDIA_URL=WIKI)
class FromMessageTest(TestCase):

    def setUp(self):
        cache.clear()
        self.magent = ThinkingEntity.objects.create(name='magent', is_biological_human=False)
        self.mood = Mood.objects.create(slug='ramp', title='ramp')

    def said(self, sender, text):
        return Message.objects.create(id=uuid.uuid4(), sender=sender, mood=self.mood, timestamp=1,
                                      content=[{'type': 'text', 'text': text}])

    def test_a_block_is_written_to_the_moods_list(self):
        with mock.patch.object(verify_block, 'add') as add:
            message = self.said(self.magent, BLOCK)
            verify_block.from_message(message, background=False)
        mood, pages, said = add.call_args.args
        self.assertEqual((mood, [p['title'] for p in pages], said),
                         (self.mood, ['Cryptograss:Moods/Instructions', 'Show:JustinHolmes-26985417'], f'#m-{message.id}'))

    def test_a_passer_by_writes_nothing(self):
        from conversations.models import ConversationParticipant
        stranger = ConversationParticipant.objects.create(name='stranger', participant_type='human')
        with mock.patch.object(verify_block, 'add') as add:
            verify_block.from_message(self.said(stranger, BLOCK), background=False)
        add.assert_not_called()

    @override_settings(PICKIPEDIA_TODO_BOT_USER='bot', PICKIPEDIA_TODO_BOT_PASSWORD='pw')
    def test_add_edits_the_list_page(self):
        bot = mock.MagicMock()
        bot.login.return_value = True
        bot.read.return_value = {'revid': 1, 'timestamp': 't', 'slots': {'main': {'content': '<todo>\n</todo>\n'}}}
        bot.edit.return_value = {'edit': {'result': 'Success'}}
        with mock.patch('conversations.services.todo_ticks.Bot', return_value=bot):
            added = verify_block.add(self.mood, verify_block.parse(BLOCK), '#m-1')
        self.assertEqual(len(added), 2)
        title, text = bot.edit.call_args.args[:2]
        self.assertEqual(title, 'VersionControl:Todo/ramp')
        self.assertEqual(len(todo.parse(text)), 2)

    @override_settings(PICKIPEDIA_TODO_BOT_USER='bot', PICKIPEDIA_TODO_BOT_PASSWORD='pw')
    def test_a_redirected_list_is_left_alone(self):
        bot = mock.MagicMock()
        bot.login.return_value = True
        bot.read.return_value = {'revid': 1, 'timestamp': 't',
                                 'slots': {'main': {'content': '#REDIRECT [[VersionControl:Todo/emergence]]'}}}
        with mock.patch('conversations.services.todo_ticks.Bot', return_value=bot):
            self.assertEqual(verify_block.add(self.mood, verify_block.parse(BLOCK), '#m-1'), [])
        bot.edit.assert_not_called()
