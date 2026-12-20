"""A turn the runner launched streams into its Mood: claimed outright, live, ended exactly."""

import base64
from datetime import datetime, timezone
import json
import uuid

from django.test import TestCase, override_settings

from conversations.models import Media, Message, Mood, MoodSession, ThinkingEntity, ToolResult, ToolUse
from conversations.services.mood_view import activity
from conversations.views import import_lines

KEY = 'k' * 64
AUTH = {'HTTP_AUTHORIZATION': f'Bearer {KEY}'}
PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32


def event(kind, content, **extra):
    """A stream-json event shaped like Claude Code 2.1's (see the module docstring of views_runner)."""
    message = {'role': kind, 'content': content}
    if kind == 'assistant':
        message.update({'model': 'claude-opus-5-5', 'id': 'msg_x', 'type': 'message', 'stop_reason': None,
                        'usage': {'input_tokens': 3, 'output_tokens': 40}})
    return {'type': kind, 'message': message, 'parent_tool_use_id': None, 'session_id': extra.pop('session_id'),
            'uuid': str(uuid.uuid4()), 'timestamp': datetime.now(timezone.utc).isoformat(), **extra}


@override_settings(MOOD_RUNNER_KEYS={'magent': KEY}, TOOL_RESULT_CONTENT_CHARS=20000)
class StreamTest(TestCase):

    @classmethod
    def setUpTestData(cls):
        ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        ThinkingEntity.objects.create(name='magent', is_biological_human=False)
        cls.mood = Mood.objects.create(slug='m26')

    def setUp(self):
        self.session = str(uuid.uuid4())

    def post(self, events, auth=AUTH, slug='m26', **body):
        payload = {'harness': 'claude-code', 'session_id': self.session, 'events': events, **body}
        return self.client.post(f'/api/moods/{slug}/stream/', json.dumps(payload),
                                content_type='application/json', **auth)

    def turn(self):
        s = self.session
        use = event('assistant', [{'type': 'tool_use', 'id': 'toolu_r1', 'name': 'Read',
                                   'input': {'file_path': '/home/magent/workspace/x.txt'}}], session_id=s)
        result = event('user', [{'type': 'tool_result', 'tool_use_id': 'toolu_r1', 'content': 'banjo\nfiddle'}],
                       session_id=s, tool_use_result={'type': 'text'})
        reply = event('assistant', [{'type': 'text', 'text': 'The second line is fiddle.'}], session_id=s)
        done = {'type': 'result', 'subtype': 'success', 'is_error': False, 'result': 'The second line is fiddle.',
                'stop_reason': 'end_turn', 'total_cost_usd': 0.0123, 'duration_ms': 4100, 'num_turns': 2,
                'session_id': s, 'uuid': str(uuid.uuid4())}
        return use, result, reply, done

    # --- who may stream ------------------------------------------------------------

    def test_a_response_s_final_usage_is_written_over_its_rows(self):
        use, result, reply, done = self.turn()
        self.post([use, result, reply])
        ours = [use['uuid'], reply['uuid'], str(uuid.uuid4())]  # one not imported: left alone
        self.assertEqual(self.post([{'type': 'usage', 'uuids': ours, 'usage': {'output_tokens': 210, 'input_tokens': 'x'}},
                                    done]).status_code, 200)
        rows = Message.objects.filter(id__in=[use['uuid'], reply['uuid']])
        self.assertEqual({r.output_tokens for r in rows}, {210})
        self.assertEqual({r.input_tokens for r in rows}, {3})  # not an int: not taken

    def test_a_line_on_the_way_to_a_tool_call_keeps_its_stop_and_isn_t_read_as_an_answer(self):
        # The poller holds it until its response says how it stopped (mood_poller.HowItStopped; #ops, 20 Dec 2026).
        s = self.session
        lead = event('assistant', [{'type': 'text', 'text': 'Now the tests.'}], session_id=s)
        lead['message']['stop_reason'] = 'tool_use'
        use, result, reply, done = self.turn()
        self.assertEqual(self.post([lead, use, result, reply, done]).status_code, 200)
        self.assertEqual(Message.objects.get(id=lead['uuid']).stop_reason, 'tool_use')
        said = self.client.get('/api/moods/recent/', {'oldest': '1', 'progress': '1'}).json()['events']
        working = {e['text']: e.get('working', False) for e in said if e.get('who') == 'magent'}
        self.assertEqual(working, {'Now the tests.': True, 'The second line is fiddle.': False})

    def test_final_usage_touches_only_the_posting_agent_s_rows_in_its_session(self):
        use, *_ = self.turn()
        self.post([use])
        self.session = str(uuid.uuid4())  # another session names it
        self.post([{'type': 'usage', 'uuids': [use['uuid']], 'usage': {'output_tokens': 999}}])
        self.assertEqual(Message.objects.get(id=use['uuid']).output_tokens, 40)

    def test_without_runner_keys_nobody_streams(self):
        with override_settings(MOOD_RUNNER_KEYS={}):
            self.assertEqual(self.post([]).status_code, 503)

    def test_a_wrong_key_is_refused(self):
        self.assertEqual(self.post([], auth={'HTTP_AUTHORIZATION': 'Bearer nope'}).status_code, 401)
        self.assertEqual(self.post([], auth={}).status_code, 401)

    def test_a_key_speaks_only_for_an_agent_the_record_knows(self):
        with override_settings(MOOD_RUNNER_KEYS={'otheragent': KEY}):
            self.assertEqual(self.post([]).status_code, 400)
        self.assertFalse(ThinkingEntity.objects.filter(name='otheragent').exists())

    def test_another_agents_claude_code_turn_is_filed_as_its_own(self):
        # re on Anthropic's models runs on Claude Code (the poller's Harnesses), posting with its own key.
        ThinkingEntity.objects.get_or_create(name='re', defaults={'is_biological_human': False})
        with override_settings(MOOD_RUNNER_KEYS={'re': KEY}):
            self.assertEqual(self.post(list(self.turn())).status_code, 200)
        senders = set(Message.objects.filter(session_id=self.session).values_list('sender_id', flat=True))
        self.assertIn('re', senders)
        self.assertNotIn('magent', senders)

    # --- a wake with full tools passes them on --------------------------------------

    def test_the_runner_says_whether_it_woke_with_full_tools_and_a_mention_carries_it(self):
        ThinkingEntity.objects.get_or_create(name='re', defaults={'is_biological_human': False})
        reply = event('assistant', [{'type': 'text', 'text': '@re have a look at the docs PR'}], session_id=self.session)
        self.assertEqual(self.post([reply], full_tools=True).status_code, 200)
        self.assertIs(MoodSession.objects.get(session_id=self.session).full_tools, True)
        mention = self.client.get('/api/mentions/re/').json()['mentions'][0]['turn']
        self.assertEqual((mention['sender'], mention['full_tools']), ('magent', True))

        self.session = str(uuid.uuid4())  # a look-only wake's mention
        reply = event('assistant', [{'type': 'text', 'text': '@re and this one'}], session_id=self.session)
        self.post([reply], full_tools=False)
        newest = self.client.get('/api/mentions/re/').json()['mentions'][0]['turn']
        self.assertEqual((newest['text'], newest['full_tools']), ('@re and this one', False))

    def test_a_handoff_for_an_agent_wakes_it_there_with_the_writers_tools(self):
        ThinkingEntity.objects.get_or_create(name='re', defaults={'is_biological_human': False})
        Mood.objects.create(slug='docs-tests-qa')
        text = ('Introducing you there.\n\n```handoff\nto: docs-tests-qa\nabout: your first wake\nfor: re\n---\n'
                'Read your letter first.\n```')
        self.post([event('assistant', [{'type': 'text', 'text': text}], session_id=self.session)], full_tools=True)
        found = self.client.get('/api/mentions/re/').json()['mentions']
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['mood'], 'docs-tests-qa')
        turn = found[0]['turn']
        self.assertEqual((turn['sender'], turn['is_human'], turn['full_tools']), ('magent', False, True))
        self.assertEqual(turn['via'], 'handoff')  # no live session behind it: woken at once
        self.assertIn('your first wake', turn['text'])
        self.assertIn('Read your letter first.', turn['text'])
        # Not for magent: a handoff wakes whom it's for, never its writer.
        self.assertEqual(self.client.get('/api/mentions/magent/').json()['mentions'], [])

    def test_a_handoff_to_itself_wakes_the_writer_only_when_asked_and_as_often_as_asked(self):
        Mood.objects.create(slug='docs-tests-qa')
        block = lambda about, wake: ('```handoff\nto: docs-tests-qa\nabout: ' + about
                                     + ('\nwake: yes' if wake else '') + '\n---\nPick this up.\n```')
        self.post([event('assistant', [{'type': 'text', 'text': block('a note for later', False)}],
                         session_id=self.session)], full_tools=True)
        self.assertEqual(self.client.get('/api/mentions/magent/').json()['mentions'], [])  # a note: rides along

        self.post([event('assistant', [{'type': 'text', 'text': block('go do it', True)}], session_id=self.session)])
        found = self.client.get('/api/mentions/magent/').json()['mentions']
        self.assertEqual(len(found), 1)
        turn = found[0]['turn']
        self.assertEqual((found[0]['mood'], turn['sender'], turn['via'], turn['full_tools']),
                         ('docs-tests-qa', 'magent', 'handoff', True))
        self.assertIn('you handed this over from #m26: go do it', turn['text'])

        # No count of them (Justin, 11 Dec 2026): thirteen in an hour, as magent sent that day, each wakes.
        for i in range(12):
            self.post([event('assistant', [{'type': 'text', 'text': block(f'again {i}', True)}],
                             session_id=self.session)])
        found = self.client.get('/api/mentions/magent/?limit=50').json()['mentions']
        self.assertEqual(len(found), 13)
        self.assertIn('again 11', ' '.join(m['turn']['text'] for m in found))

    def test_a_runner_that_doesnt_say_leaves_it_unsaid(self):
        self.post([event('assistant', [{'type': 'text', 'text': 'hi'}], session_id=self.session)])
        self.assertIsNone(MoodSession.objects.get(session_id=self.session).full_tools)
        self.post([], full_tools='yes')  # not a boolean: ignored
        self.assertIsNone(MoodSession.objects.get(session_id=self.session).full_tools)

    def test_a_persons_mention_carries_no_such_claim(self):
        ThinkingEntity.objects.get_or_create(name='re', defaults={'is_biological_human': False})
        Message.objects.create(id=uuid.uuid4(), sender_id='justin', mood=self.mood, content='@re hello',
                               timestamp=1, source_file='mood-post')
        turn = self.client.get('/api/mentions/re/').json()['mentions'][0]['turn']
        self.assertNotIn('full_tools', turn)

    def test_a_bad_body_is_refused(self):
        response = self.client.post('/api/moods/m26/stream/', json.dumps({'session_id': 'nope', 'events': []}),
                                    content_type='application/json', **AUTH)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.post([], harness='codex').status_code, 400)
        self.assertEqual(self.post([], slug='nowhere').status_code, 404)

    # --- what a stream does ----------------------------------------------------------

    def test_a_turn_streams_into_the_mood_and_ends_exactly(self):
        use, result, reply, done = self.turn()

        self.assertEqual(self.post([use]).status_code, 200)
        self.assertEqual(MoodSession.mood_for(self.session), self.mood)  # claimed outright
        self.assertEqual(activity(self.mood)['doing'], 'reading')  # live, mid-turn

        self.post([result, reply])
        self.assertIsNotNone(activity(self.mood))  # said something, but not done yet
        body = self.post([done]).json()
        self.assertTrue(body['finished'])
        self.assertIsNone(activity(self.mood))  # done, exactly when it was

        turns = self.client.get('/api/moods/m26/turns/').json()
        self.assertEqual([t['text'] for t in turns['turns']], ['The second line is fiddle.'])
        self.assertEqual([s['tool'] for s in turns['steps']], ['Read'])
        step = self.client.get(f"/api/moods/m26/steps/{turns['steps'][0]['id']}/").json()
        self.assertEqual(step['result']['text'], 'banjo\nfiddle')
        cost = Message.objects.get(sender_id='system', content__type='turn-result')
        self.assertEqual((cost.content['cost_usd'], cost.mood), (0.0123, self.mood))

    def test_the_runner_says_the_effort_a_turn_ran_at(self):
        # Stream events don't carry it, and the transcript that does may never
        # reach a watcher: the runner sends it with each post.
        use, result, reply, done = self.turn()
        self.post([use, result, reply, done], effort='high')
        agent_rows = Message.objects.filter(session_id=self.session, sender_id='magent')
        self.assertEqual(set(agent_rows.values_list('effort', flat=True)), {'high'})
        self.assertFalse(Message.objects.filter(session_id=self.session, sender_id='justin', effort='high').exists())
        self.post([], effort='<script>')  # not an effort: ignored
        self.assertEqual(set(agent_rows.values_list('effort', flat=True)), {'high'})

    def test_posting_the_same_events_again_adds_nothing(self):
        events = list(self.turn())
        self.post(events)
        count = Message.objects.count()
        self.post(events)
        self.assertEqual(Message.objects.count(), count)

    def test_the_transcript_of_the_same_turn_fills_in_rather_than_repeats(self):
        use, result, reply, done = self.turn()
        self.post([use, result, reply, done])
        count = Message.objects.count()
        # What the watcher later sends for the same reply: same uuid, plus
        # what only a transcript knows.
        line = json.dumps({'type': 'assistant', 'uuid': reply['uuid'], 'parentUuid': result['uuid'],
                           'sessionId': self.session, 'timestamp': '2026-10-01T23:00:01.000Z',
                           'userType': 'external', 'isSidechain': False, 'cwd': '/home/magent/workspace',
                           'gitBranch': 'main', 'effort': 'high', 'perTurnEffort': 'xhigh',
                           'message': reply['message'] | {'stop_reason': 'end_turn',
                                                          'usage': {'input_tokens': 3, 'output_tokens': 322}}})
        self.assertEqual(Message.objects.get(id=reply['uuid']).output_tokens, 40)  # the stream's, mid-response
        import_lines([line], source='hunter-watcher', username='justin')
        self.assertEqual(Message.objects.count(), count)
        stored = Message.objects.get(id=reply['uuid'])
        self.assertEqual((stored.effort, stored.cwd, str(stored.parent_id)), ('xhigh', '/home/magent/workspace',
                                                                          result['uuid']))
        self.assertEqual(stored.output_tokens, 322)  # the response's final count

    def test_what_streams_in_is_redacted_and_its_images_kept(self):
        s = self.session
        secret = event('assistant', [{'type': 'text', 'text': 'export GITHUB_TOKEN=zq8Fh2kLm0xY'}], session_id=s)
        shot = event('user', [{'type': 'tool_result', 'tool_use_id': 'toolu_s1', 'content': [
            {'type': 'text', 'text': 'took it'},
            {'type': 'image', 'source': {'type': 'base64', 'media_type': 'image/png',
                                         'data': base64.b64encode(PNG).decode()}}]}], session_id=s)
        self.post([secret, shot])
        self.assertNotIn('zq8Fh2kLm0xY', json.dumps(Message.objects.get(id=secret['uuid']).content))
        self.assertIn(Media.objects.get().url, ToolResult.objects.get(tool_use_id='toolu_s1').content)

    def test_a_helpers_events_are_its_own_sidechain(self):
        helper = event('assistant', [{'type': 'text', 'text': 'helper speaking'}], session_id=self.session,
                       parent_tool_use_id='toolu_agent1')
        self.post([helper])
        self.assertTrue(Message.objects.get(id=helper['uuid']).is_sidechain)

    def launched(self, tool, tool_id, args, result_text):
        s = self.session
        use = event('assistant', [{'type': 'tool_use', 'id': tool_id, 'name': tool, 'input': args}], session_id=s)
        result = event('user', [{'type': 'tool_result', 'tool_use_id': tool_id, 'content': result_text}],
                       session_id=s, tool_use_result={'type': 'text'})
        return use, result

    def test_a_task_that_ends_on_the_stream_ends_in_the_mood(self):
        from conversations.services.mood_view import background_tasks
        s = self.session
        use, result = self.launched('Agent', 'toolu_a1', {'description': 'Map the upload paths', 'prompt': 'map them'},
                                    'Async agent launched successfully.\nagentId: a1ea9e0b8e4239091 (internal ID)')
        self.post([use, result])
        [task] = background_tasks(self.mood)
        self.assertEqual((task['id'], task['kind'], task['label'], task['step']),
                         ('a1ea9e0b8e4239091', 'helper', 'Map the upload paths', use['uuid']))
        # What Claude Code's stream says when it finishes -- the transcript's
        # copy reaches only a watcher, if one is watching.
        notice = {'type': 'system', 'subtype': 'task_notification', 'task_id': 'a1ea9e0b8e4239091',
                  'tool_use_id': 'toolu_a1', 'status': 'completed', 'output_file': '/tmp/x.output',
                  'summary': 'Agent "Map the upload paths" finished', 'uuid': str(uuid.uuid4()), 'session_id': s}
        self.post([notice])
        self.assertEqual(background_tasks(self.mood), [])
        count = Message.objects.count()
        self.post([notice])  # posted again: the same row
        self.assertEqual(Message.objects.count(), count)
        # One that names no task is no notice.
        self.post([{**notice, 'task_id': 'a b', 'uuid': str(uuid.uuid4())}])
        self.assertEqual(Message.objects.count(), count)

    def test_a_turn_that_ends_stops_what_it_left_running(self):
        from conversations.services.mood_view import background_tasks
        use, result = self.launched('Bash', 'toolu_b1', {'command': 'sleep 600', 'description': 'Wait ten minutes'},
                                    'Command running in background with ID: bq7. Output is being written to: /tmp/q')
        self.post([use, result])
        self.assertEqual([t['id'] for t in background_tasks(self.mood)], ['bq7'])
        # claude -p stops it with the turn, and its notice of that can be lost:
        # the turn's end is enough.
        *_, done = self.turn()
        self.post([done])
        self.assertEqual(background_tasks(self.mood), [])

    def test_a_commands_output_is_shown_and_leaves_the_pie_alone(self):
        # /context's answer is a "<synthetic>" message that read nothing.
        Message.objects.create(id=uuid.uuid4(), sender_id='magent', mood=self.mood, session_id=str(uuid.uuid4()),
                               content=[{'type': 'text', 'text': 'Before.'}], timestamp=1, input_tokens=3,
                               cache_read_input_tokens=400_000, model_backend='claude-opus-5-5')
        s = self.session
        table = event('assistant', [{'type': 'text', 'text': '## Context Usage\n\n**Tokens:** 400k / 1m (40%)'}],
                      session_id=s)
        table['message'].update({'model': '<synthetic>', 'stop_reason': 'end_turn',
                                 'usage': {'input_tokens': 0, 'output_tokens': 0}})
        done = {'type': 'result', 'subtype': 'success', 'is_error': False, 'result': table['message']['content'][0]['text'],
                'num_turns': 0, 'local_command': 'context', 'session_id': s, 'uuid': str(uuid.uuid4())}
        self.post([table, done])
        turns = self.client.get('/api/moods/m26/turns/').json()
        self.assertIn('Context Usage', turns['turns'][-1]['text'])
        self.assertEqual(turns['emergents']['magent']['context']['tokens'], 400_003)

    def test_a_compaction_streams_in_as_one_and_is_the_session_to_resume(self):
        # `/compact` run by the poller: no reply, just the summary the session
        # goes on from. It must count as the agent's, or the next wake would
        # resume the session from before it, uncompacted.
        older = str(uuid.uuid4())
        Message.objects.create(id=uuid.uuid4(), sender_id='magent', mood=self.mood, session_id=older,
                               content=[{'type': 'text', 'text': 'Before.'}], timestamp=1,
                               input_tokens=3, cache_read_input_tokens=900_000, model_backend='claude-opus-5-5')
        s = self.session
        boundary = {'type': 'system', 'subtype': 'compact_boundary', 'session_id': s, 'uuid': str(uuid.uuid4()),
                    'compact_metadata': {'trigger': 'manual', 'pre_tokens': 970145, 'post_tokens': 12650}}
        summary = event('user', 'This session is being continued from a previous conversation that ran out '
                        'of context. The summary below covers the earlier portion of the conversation.\n\n'
                        'Summary:\n1. Banjo setlist.', session_id=s, isReplay=True)
        stdout = event('user', '<local-command-stdout>Compacted </local-command-stdout>', session_id=s, isReplay=True)
        done = {'type': 'result', 'subtype': 'success', 'is_error': False, 'result': '', 'num_turns': 0,
                'total_cost_usd': 0.4, 'local_command': 'compact', 'session_id': s, 'uuid': str(uuid.uuid4())}
        self.assertTrue(self.post([boundary, summary, stdout, done]).json()['finished'])

        sessions = self.client.get('/api/moods/m26/sessions/', {'sender': 'magent'}).json()['sessions']
        self.assertEqual(sessions[0]['session_id'], s)
        turns = self.client.get('/api/moods/m26/turns/').json()
        self.assertEqual(len(turns['compactions']), 1)
        self.assertIn('Banjo setlist', turns['compactions'][0]['html'])
        self.assertEqual([t['text'] for t in turns['turns']], ['Before.'])  # no stray "Compacted" turn
        # The pie: about the summary's size, until a turn measures it.
        context = turns['emergents']['magent']['context']
        self.assertTrue(context['compacted'])
        self.assertLess(context['tokens'], 100)


@override_settings(MOOD_RUNNER_KEYS={'magent': KEY})
class PulseAndQuietTest(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.justin = ThinkingEntity.objects.create(name='justin', is_biological_human=True)
        cls.magent = ThinkingEntity.objects.create(name='magent', is_biological_human=False)
        cls.mood = Mood.objects.create(slug='m26')
        Mood.objects.create(slug='quiet-one')

    def test_the_pulse_shows_every_mood_at_a_glance(self):
        Message.objects.create(id=uuid.uuid4(), sender=self.justin, mood=self.mood, content='from the web',
                               timestamp=1, source_file='mood-web')
        reply = Message.objects.create(id=uuid.uuid4(), sender=self.magent, mood=self.mood,
                                       content=[{'type': 'text', 'text': 'hi'}], timestamp=2, stop_reason='end_turn')
        pulse = {m['slug']: m for m in self.client.get('/api/moods/pulse/').json()['moods']}
        self.assertEqual(pulse['m26']['newest']['id'], str(reply.id))
        self.assertEqual(pulse['m26']['last_web_post']['sender'], 'justin')
        self.assertEqual(pulse['m26']['last_human']['sender'], 'justin')
        self.assertIsNone(pulse['m26']['activity'])
        self.assertIsNone(pulse['quiet-one']['newest'])

    def test_a_screen_records_a_dot_marked_as_its_own(self):
        def post(body, auth=AUTH):
            return self.client.post('/api/moods/m26/quiet/', json.dumps(body),
                                    content_type='application/json', **auth)
        self.assertEqual(post({'reason': 'x'}, auth={}).status_code, 401)
        self.assertEqual(post({'reason': 'x', 'by': 'not one word'}).status_code, 400)
        self.assertEqual(post({'reason': 'two people <b>sorting</b> the bus; GITHUB_TOKEN=zq8Fh2kLm0xY'}).status_code, 201)
        quiet = self.client.get('/api/moods/m26/turns/').json()['quiet']
        self.assertEqual(len(quiet), 1)
        self.assertEqual(quiet[0]['by'], 'screen')
        self.assertNotIn('<b>', quiet[0]['reason'])
        self.assertNotIn('zq8Fh2kLm0xY', quiet[0]['reason'])
        stored = Message.objects.get(id=quiet[0]['id'])
        self.assertIsNone(stored.session_id)  # never a session anyone would resume
        self.assertIsNone(stored.cost_usd)
        self.assertIsNone(activity(self.mood))
        # What the screen's own call cost, when the runner says: spend by kind counts it.
        posted = post({'reason': 'small talk', 'cost_usd': 0.0021})
        self.assertEqual(Message.objects.get(id=posted.json()['id']).cost_usd, 0.0021)

    def test_a_runner_says_its_agents_instructions_are_degraded_once_per_change(self):
        # One plain line for the people in the Mood: what failed, since when, for which agent (emergence todo,
        # 29 Oct). Said again only when what's wrong changes, and once more when it's whole again.
        from conversations.services.mood_view import event_line

        def post(body, auth=AUTH):
            return self.client.post('/api/moods/m26/degraded/', json.dumps(body),
                                    content_type='application/json', **auth)
        wrong = ['standing (Cryptograss:Emergents/GeneralOrders): HTTP 503, since 2026-10-29T12:00Z; '
                 'the copy read here at 2026-10-28T09:00Z (revision 11481) stands']
        self.assertEqual(post({'lines': wrong}, auth={}).status_code, 401)
        self.assertEqual(post({'lines': 'no'}).status_code, 400)
        first = post({'lines': wrong}).json()
        self.assertTrue(first['said'])
        self.assertFalse(post({'lines': wrong}).json()['said'])  # the next wake: nothing changed, nothing written
        self.assertTrue(post({'lines': wrong + ['moods (Cryptograss:Moods/Instructions): HTTP 503, since '
                                                '2026-10-29T12:10Z; never read here, so left out']}).json()['said'])
        self.assertTrue(post({'lines': []}).json()['said'])  # whole again
        self.assertFalse(post({'lines': []}).json()['said'])
        rows = list(Message.objects.filter(mood=self.mood, source_file='instructions').order_by('created_at'))
        self.assertEqual([len(r.content['lines']) for r in rows], [1, 2, 0])
        self.assertEqual(rows[0].content['agent'], 'magent')  # a stored line keeps the key it was written with
        self.assertTrue(event_line(rows[0].content).startswith("⚠ magent's instructions are degraded: standing ("))
        self.assertEqual(event_line(rows[2].content), "✓ magent's instructions are whole again")
        page = self.client.get('/api/moods/m26/turns/').json()
        self.assertEqual([(e['type'], e['agent'], len(e['lines'])) for e in page['events']],
                         [('degraded', 'magent', 1), ('degraded', 'magent', 2), ('degraded', 'magent', 0)])

    def test_a_runner_says_why_a_mention_is_held(self):
        from django.core.cache import cache
        cache.delete('held:m26')

        def post(body, auth=AUTH):
            return self.client.post('/api/moods/m26/held/', json.dumps(body),
                                    content_type='application/json', **auth)
        Message.objects.create(id=uuid.uuid4(), sender=self.justin, mood=self.mood, content='@magent hello?',
                               source_file='mood-web')
        self.assertEqual(activity(self.mood)['doing'], 'waking')
        self.assertEqual(post({'reason': 'x'}, auth={}).status_code, 401)
        self.assertEqual(post({'reason': 'x', 'until': 'soonish'}).status_code, 400)
        self.assertEqual(post({'reason': '30 wakes <i>this hour</i> already', 'until': '2026-10-02T23:15:00Z'}).status_code, 200)
        shown = self.client.get('/api/moods/m26/turns/').json()['activity']
        self.assertEqual((shown['doing'], shown['why'], shown['until']),
                         ('held', '30 wakes this hour already', '2026-10-02T23:15:00+00:00'))
        self.assertEqual(post({'reason': ''}).status_code, 200)  # lifted
        self.assertEqual(activity(self.mood)['doing'], 'waking')

    def test_a_runner_says_its_turn_is_still_running(self):
        """A tool call can run half an hour and write nothing (Justin, #usage, 28 Oct)."""
        import time
        from django.core.cache import cache
        cache.delete('running:m26')

        def post(body, auth=AUTH):
            return self.client.post('/api/moods/m26/running/', json.dumps(body),
                                    content_type='application/json', **auth)
        self.assertEqual(post({'since': time.time()}, auth={}).status_code, 401)
        self.assertEqual(post({'since': 'a while'}).status_code, 400)
        self.assertEqual(post({'since': time.time() - 60}).status_code, 200)
        Message.objects.create(id=uuid.uuid4(), sender=self.justin, mood=self.mood, content='@magent you there?',
                               source_file='mood-web')
        self.assertEqual(activity(self.mood)['doing'], 'still at work')
        self.assertEqual(post({'since': None}).status_code, 200)  # it ended
        self.assertEqual(activity(self.mood)['doing'], 'waking')

    def test_waiting_for_another_agent_shows_as_such(self):
        # Justin, 24 Oct: the wait showed only as its quiet dot; the hold saying whom it waits for wasn't drawn.
        from django.core.cache import cache
        from conversations.services.mood_view import activities
        cache.delete('held:m26')
        Message.objects.create(id=uuid.uuid4(), sender=self.justin, mood=self.mood, content='@re and @magent, thoughts?',
                               source_file='mood-web')
        Message.objects.create(id=uuid.uuid4(), sender=self.magent, mood=self.mood, session_id=str(uuid.uuid4()),
                               content=[{'type': 'text', 'text': '<wait for="re"/>'}], stop_reason='end_turn')
        self.assertEqual(self.client.post('/api/moods/m26/held/', json.dumps({'reason': 'waiting for re'}),
                                          content_type='application/json', **AUTH).status_code, 200)
        mine = [a for a in activities(self.mood) if a['emergent'] == 'magent']
        self.assertEqual([(a['doing'], a['why']) for a in mine], [('held', 'waiting for re')])
        quiet = self.client.get('/api/moods/m26/turns/').json()['quiet']
        self.assertEqual([q['reason'] for q in quiet], ['waiting for re'])  # its reply: a silence, not a turn
        cache.delete('moods-live')
        live = self.client.get('/api/moods/live/').json()['moods']['m26']
        self.assertEqual(live['waiting'], [{'emergent': 'magent', 'for': 're'}])  # for the page to say aloud

    def test_a_wait_says_what_for(self):
        # Justin, 24 Oct: "waiting for re to <1-5 word summary>".
        from django.core.cache import cache
        from conversations.services.mood_view import quiet_reason
        self.assertEqual(quiet_reason('<wait for="re" to="to settle the schema"/>')['reason'],
                         'waiting for re to settle the schema')
        self.assertEqual(quiet_reason('<wait for="re" to="a b c d e f g h i j"/>')['reason'],
                         'waiting for re to a b c d e f g h')  # eight words at most
        cache.delete('held:m26')
        Message.objects.create(id=uuid.uuid4(), sender=self.justin, mood=self.mood, content='@re and @magent, thoughts?',
                               source_file='mood-web')
        Message.objects.create(id=uuid.uuid4(), sender=self.magent, mood=self.mood, session_id=str(uuid.uuid4()),
                               content=[{'type': 'text', 'text': '<wait for="re" to="settle the schema"/>'}],
                               stop_reason='end_turn')
        self.client.post('/api/moods/m26/held/', json.dumps({'reason': 'waiting for re to settle the schema'}),
                         content_type='application/json', **AUTH)
        cache.delete('moods-live')
        live = self.client.get('/api/moods/live/').json()['moods']['m26']
        self.assertEqual(live['waiting'], [{'emergent': 'magent', 'for': 're', 'to': 'settle the schema'}])

    def test_recent_context_only_when_asked(self):
        for i in range(5):
            Message.objects.create(id=uuid.uuid4(), sender=self.justin, mood=self.mood, content=f'line {i}',
                                   timestamp=i)
        turns = self.client.get('/api/moods/m26/turns/?limit=2').json()['turns']
        self.assertEqual([t['text'] for t in turns], ['line 3', 'line 4'])
