"""HTTP/WebSocket contract checks, runnable once uv sync installs dependencies."""
import asyncio
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

AVAILABLE = all(importlib.util.find_spec(name) for name in ('fastapi', 'httpx', 'soundfile', 'qrcode'))

@unittest.skipUnless(AVAILABLE, 'Run uv sync to install API test dependencies')
class APITests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from ktvibes import main
        from ktvibes.queue import State
        self.main = main
        self.temp = tempfile.TemporaryDirectory()
        async def idle_worker(*args):
            await asyncio.Event().wait()
        self.patches = [patch.object(main, 'state', State()), patch.object(main, 'CACHE', Path(self.temp.name)),
                        patch.object(main.worker, 'run', idle_worker)]
        for item in self.patches:
            item.start()
        self.client_context = TestClient(main.app)
        self.client = self.client_context.__enter__()

    def tearDown(self):
        self.client_context.__exit__(None, None, None)
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def test_current_lyrics_empty_stage(self):
        response = self.client.get('/api/current/lyrics')
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()['key'])
        self.assertIsNone(response.json()['lines'])

    def test_current_lyrics_returns_units(self):
        self.main.state.current = {'key': 'k1', 'id': 'aaaaaaaaaaa', 'lyrics_rev': 2,
                                   'lyrics': [{'t': 1.0, 'text': 'hi', 'units': [['hi', 1.0, 1.5]]}]}
        body = self.client.get('/api/current/lyrics').json()
        self.assertEqual(body['key'], 'k1')
        self.assertEqual(body['lyrics_rev'], 2)
        self.assertEqual(body['lines'][0]['units'][0][0], 'hi')

    def test_update_pulls_only_a_clean_checkout(self):
        import subprocess
        root = Path(self.temp.name)
        (root / '.git').mkdir()
        calls = []
        def fake_git(command, **kwargs):
            calls.append(command[3])
            output = {'status': ' M ktvibes/main.py', 'rev-parse': 'abc1234'}.get(command[3], '')
            return subprocess.CompletedProcess(command, 0, output, '')
        with patch.object(self.main, 'ROOT', root), patch('subprocess.run', fake_git):
            with self.assertRaises(SystemExit):
                self.main.update()
            self.assertNotIn('pull', calls)

    def test_lyrics_can_be_searched_and_chosen_by_hand(self):
        import json
        folder = Path(self.temp.name) / 'aaaaaaaaaaa'
        folder.mkdir()
        (folder / 'meta.json').write_text(json.dumps({'artist': 'Simple Plan', 'title': 'Perfect', 'duration': 280}), encoding='utf-8')
        record = {'id': 7, 'trackName': 'Perfect', 'artistName': 'Simple Plan', 'duration': 278, 'syncedLyrics': '[00:10.00]Hey dad look at me'}
        async def search(query, duration):
            self.assertEqual(query, 'simple plan perfect')
            return [record]
        async def fetch(record_id):
            return record if record_id == 7 else None
        with patch.object(self.main.lyrics, 'search', search), patch.object(self.main.lyrics, 'record', fetch):
            options = self.client.get('/api/songs/aaaaaaaaaaa/lyrics', params={'q': ' simple plan perfect '}).json()
            self.assertEqual((options[0]['id'], options[0]['difference'], options[0]['preview']), (7, -2, ['Hey dad look at me']))
            self.assertEqual(self.client.post('/api/songs/aaaaaaaaaaa/lyrics', json={'id': 8}).status_code, 404)
            self.assertEqual(self.client.post('/api/songs/aaaaaaaaaaa/lyrics', json={'id': 7}).status_code, 200)
        self.assertEqual((folder / 'lyrics.lrc').read_text(encoding='utf-8'), record['syncedLyrics'])
        self.assertEqual(json.loads((folder / 'meta.json').read_text(encoding='utf-8'))['lyrics_identity'], ['Simple Plan', 'Perfect'])

    def test_recent_lists_played_songs_newest_first(self):
        import json
        cache = Path(self.temp.name)
        for index, (video_id, stems) in enumerate([('aaaaaaaaaaa', True), ('bbbbbbbbbbb', True), ('ccccccccccc', False), ('ddddddddddd', True)]):
            folder = cache / video_id
            folder.mkdir()
            (folder / 'meta.json').write_text(json.dumps({'artist': '아이유', 'title': f'Song {index}'}), encoding='utf-8')
            if stems:
                (folder / 'no_vocals.wav').touch()
                (folder / 'vocals.wav').touch()
        # ddd is prepared but never played; ccc was played but its stems are gone.
        self.main.state.played = {'aaaaaaaaaaa': 1.0, 'bbbbbbbbbbb': 2.0, 'ccccccccccc': 3.0}
        songs = self.client.get('/api/recent').json()
        self.assertEqual([s['id'] for s in songs], ['bbbbbbbbbbb', 'aaaaaaaaaaa'])
        self.assertEqual(songs[0]['artist'], '아이유')

    def test_songbook_lists_numbered_prepared_songs_in_order(self):
        import json
        cache = Path(self.temp.name)
        for video_id, number in [('aaaaaaaaaaa', 10002), ('bbbbbbbbbbb', 10001), ('ccccccccccc', None)]:
            folder = cache / video_id
            folder.mkdir()
            meta = {'artist': '아이유', 'title': video_id, **({'number': number} if number else {})}
            (folder / 'meta.json').write_text(json.dumps(meta), encoding='utf-8')
            (folder / 'no_vocals.wav').touch()
            (folder / 'vocals.wav').touch()
        songs = self.client.get('/api/songbook').json()
        self.assertEqual([(s['number'], s['id']) for s in songs], [(10001, 'bbbbbbbbbbb'), (10002, 'aaaaaaaaaaa')])
        self.assertIsInstance(songs[0]['prepared'], float)
        # When each was last sung, so the remote's Recent sorts by the later of sung and prepared.
        self.main.state.played = {'aaaaaaaaaaa': 5.0}
        songs = {s['id']: s for s in self.client.get('/api/songbook').json()}
        self.assertEqual((songs['aaaaaaaaaaa']['played'], songs['bbbbbbbbbbb']['played']), (5.0, None))

    def test_delete_song_removes_download_and_history(self):
        import json
        cache = Path(self.temp.name)
        folder = cache / 'aaaaaaaaaaa'
        folder.mkdir()
        (folder / 'meta.json').write_text(json.dumps({'artist': 'IU', 'title': 'Blueming'}), encoding='utf-8')
        (folder / 'no_vocals.flac').touch()
        (folder / 'vocals.flac').touch()
        self.main.state.played = {'aaaaaaaaaaa': 1.0}
        self.assertEqual(len(self.client.get('/api/recent').json()), 1)
        self.assertEqual(self.client.delete('/api/songs/aaaaaaaaaaa').status_code, 200)
        self.assertFalse(folder.exists())
        self.assertEqual(self.main.state.played, {})
        self.assertEqual(self.client.get('/api/recent').json(), [])
        self.assertEqual(self.client.delete('/api/songs/aaaaaaaaaaa').status_code, 404)
        self.assertEqual(self.client.delete('/api/songs/..%2F..%2Fetc').status_code, 404)

    def test_delete_refuses_queued_song(self):
        song = {'id': 'abcdefghijk', 'artist': 'IU', 'title': '좋은 날'}
        (Path(self.temp.name) / song['id']).mkdir()
        self.client.post('/api/queue', json=song)
        response = self.client.delete(f"/api/songs/{song['id']}")
        self.assertEqual(response.status_code, 409)
        self.assertTrue((Path(self.temp.name) / song['id']).is_dir())

    def test_ambient_lists_cached_videos(self):
        cache = Path(self.temp.name)
        for video_id in ('bbbbbbbbbbb', 'aaaaaaaaaaa', 'not-an-id'):
            (cache / video_id).mkdir()
            (cache / video_id / 'video.mp4').touch()
            if video_id != 'aaaaaaaaaaa':  # a failed song leaves its video without stems
                for name in ('vocals', 'no_vocals'):
                    (cache / video_id / f'{name}.opus').touch()
        (cache / 'ccccccccccc').mkdir()  # audio only
        self.assertEqual(self.client.get('/api/ambient').json(), ['bbbbbbbbbbb'])

    def test_duplicate_queue_request_conflicts(self):
        song = {'id': 'abcdefghijk', 'artist': 'IU', 'title': '좋은 날'}
        self.assertEqual(self.client.post('/api/queue', json=song).status_code, 201)
        response = self.client.post('/api/queue', json=song)
        self.assertEqual(response.status_code, 409)
        self.assertIn('already', response.json()['detail'])

    def test_play_next_puts_a_song_first_without_duplicating_it(self):
        first, second = ({'id': video_id, 'artist': 'IU', 'title': title} for video_id, title in (('aaaaaaaaaaa', 'One'), ('bbbbbbbbbbb', 'Two')))
        self.client.post('/api/queue', json=first)
        waiting = self.client.post('/api/queue', json=second).json()
        moved = self.client.post('/api/queue/next', json=second)
        self.assertEqual((moved.status_code, moved.json()['key']), (200, waiting['key']))
        self.assertEqual([i['id'] for i in self.main.state.upcoming], ['bbbbbbbbbbb', 'aaaaaaaaaaa'])
        added = self.client.post('/api/queue/next', json={**first, 'id': 'ccccccccccc'}).json()
        self.assertEqual([i['key'] for i in self.main.state.upcoming][0], added['key'])
        self.assertEqual(self.client.post('/api/queue/next', json={**first, 'id': '../secret'}).status_code, 422)
        self.assertEqual(self.client.post('/api/queue/next', json={**first, 'title': ' '}).status_code, 422)

    def test_play_next_refuses_the_song_on_stage_and_a_full_queue(self):
        from ktvibes.queue import State, QUEUE_LIMIT
        self.main.state.current = State.entry('aaaaaaaaaaa', 'IU', 'On stage')
        response = self.client.post('/api/queue/next', json={'id': 'aaaaaaaaaaa', 'artist': 'IU', 'title': 'On stage'})
        self.assertEqual(response.status_code, 409)
        self.assertIn('already', response.json()['detail'])
        self.main.state.upcoming = [State.entry(f'{n:011d}', 'A', str(n)) for n in range(QUEUE_LIMIT)]
        for path in ('/api/queue', '/api/queue/next'):
            response = self.client.post(path, json={'id': 'bbbbbbbbbbb', 'artist': 'IU', 'title': 'New'})
            self.assertEqual((response.status_code, response.json()['detail']), (409, 'Queue is full'))
        # Moving a song that is already waiting doesn't grow the queue, so a full queue allows it.
        last = self.main.state.upcoming[-1]
        response = self.client.post('/api/queue/next', json={'id': last['id'], 'artist': 'A', 'title': last['title']})
        self.assertEqual(response.status_code, 200)
        self.assertIs(self.main.state.upcoming[0], last)

    def lyrics_song(self):
        import json
        folder = Path(self.temp.name) / 'aaaaaaaaaaa'
        folder.mkdir()
        (folder / 'meta.json').write_text(json.dumps({'artist': 'Aimer', 'title': 'Ref:rain', 'duration': 250}), encoding='utf-8')

    @staticmethod
    def lrclib_error(status, headers=None):
        from types import SimpleNamespace
        error = RuntimeError(f'LRCLIB answered {status}')
        error.response = SimpleNamespace(status_code=status, headers=headers or {})
        async def fail(*args, **kwargs):
            raise error
        return fail

    def test_lrclib_rate_limits_pass_through_with_retry_after(self):
        self.lyrics_song()
        cases = [(429, {'Retry-After': '3'}, '3', 'LRCLIB is limiting lyric lookups. Please wait 3 seconds, then try again.'),
                 (429, {}, '5', None), (429, {'Retry-After': 'Wed, 21 Oct 2026 07:28:00 GMT'}, '5', None),
                 (429, {'Retry-After': '3600'}, '60', None), (503, {}, '1', 'LRCLIB is busy. Please wait 1 second, then try again.')]
        for status, headers, wait, message in cases:
            with patch.object(self.main.lyrics, 'candidates', self.lrclib_error(status, headers)):
                response = self.client.get('/api/songs/aaaaaaaaaaa/lyrics')
            self.assertEqual((response.status_code, response.headers['retry-after']), (status, wait))
            if message:
                self.assertEqual(response.json()['detail'], message)
        with patch.object(self.main.lyrics, 'search', self.lrclib_error(429, {'Retry-After': '2'})):
            self.assertEqual(self.client.get('/api/songs/aaaaaaaaaaa/lyrics', params={'q': 'aimer'}).status_code, 429)
        with patch.object(self.main.lyrics, 'record', self.lrclib_error(503)):
            response = self.client.post('/api/songs/aaaaaaaaaaa/lyrics', json={'id': 7})
            self.assertEqual((response.status_code, response.headers['retry-after']), (503, '1'))
        # Any other failure is still a plain 502, with no wait to honour.
        with patch.object(self.main.lyrics, 'candidates', self.lrclib_error(500)):
            response = self.client.get('/api/songs/aaaaaaaaaaa/lyrics')
        self.assertEqual(response.status_code, 502)
        self.assertNotIn('retry-after', response.headers)

    def test_run_opens_the_browser_only_when_asked(self):
        import threading
        import uvicorn
        for value, opens in (('1', True), ('', False), ('0', False)):
            started = []
            with patch.dict('os.environ', {'KTVIBES_OPEN_BROWSER': value}), patch('sys.argv', ['ktvibes']), \
                 patch.object(uvicorn, 'run'), patch.object(self.main.worker, 'missing_tools', return_value=[]), \
                 patch.object(self.main, 'choose_port', return_value=8765), \
                 patch.object(threading, 'Thread', lambda target, daemon: started.append(target) or Mock()):
                self.main.run()
            self.assertEqual(started, [self.main.open_browser] if opens else [])

    def test_run_prints_the_phone_remote_address(self):
        # The TV no longer spells the address out; the terminal does, for anyone who can't scan.
        import io
        import uvicorn
        out = io.StringIO()
        with patch('sys.argv', ['ktvibes']), patch.object(uvicorn, 'run'), \
             patch.object(self.main.worker, 'missing_tools', return_value=[]), \
             patch.object(self.main, 'choose_port', return_value=8765), \
             patch.object(self.main, 'remote_url', return_value='http://10.0.0.5:8765/remote'), patch('sys.stdout', out):
            self.main.run()
        self.assertIn('Phone remote: http://10.0.0.5:8765/remote', out.getvalue())

    def run_with_ports(self, busy, ktvibes=None, env=None, last=None):
        """Run with the given ports, or (host, port) pairs, held by other programs. ktvibes maps some
        of those ports to what is_ktvibes says there (True, or None for no answer in time); last is the
        port the cache records. Returns the port uvicorn was started on, or the SystemExit raised instead."""
        import io
        import os
        import uvicorn
        ktvibes = ktvibes or {}
        def connect(address, timeout):
            if address[1] in busy or address in busy:
                return Mock()
            raise OSError
        cache = Path(tempfile.mkdtemp(dir=self.temp.name))
        if last:
            (cache / self.main.PORT_FILE).write_text(str(last))
        with patch.dict('os.environ', env or {}), patch.object(self.main, 'PORT', 8765), \
             patch.object(self.main, 'CACHE', cache), \
             patch('sys.argv', ['ktvibes']), patch.object(uvicorn, 'run') as run, \
             patch.object(self.main.worker, 'missing_tools', return_value=[]), \
             patch.object(self.main.socket, 'create_connection', side_effect=connect), \
             patch.object(self.main, 'is_ktvibes', side_effect=lambda port: ktvibes.get(port, False)), \
             patch('sys.stdout', io.StringIO()):
            for name in ('KTVIBES_PORT', 'KTVIBES_REMOTE_URL'):
                if name not in (env or {}):
                    os.environ.pop(name, None)
            try:
                self.main.run()
            except SystemExit as stopped:
                run.assert_not_called()
                return stopped
            port = run.call_args.kwargs['port']
            self.assertEqual((cache / self.main.PORT_FILE).read_text(), str(port))
            return port

    def test_run_moves_to_the_next_free_port(self):
        self.assertEqual(self.run_with_ports(busy=()), 8765)
        self.assertEqual(self.run_with_ports(busy={8765, 8766}), 8767)
        # A program that doesn't answer in time is another program too, unless the cache says KTVibes ran there.
        self.assertEqual(self.run_with_ports(busy={8765}, ktvibes={8765: None}), 8766)

    def test_run_checks_ipv6_localhost_too(self):
        # A browser may reach another program on [::1]:8765 while KTVibes listens on IPv4 only.
        self.assertEqual(self.run_with_ports(busy={('::1', 8765)}), 8766)

    def test_run_does_not_start_a_second_ktvibes(self):
        stopped = self.run_with_ports(busy={8765, 8766}, ktvibes={8766: True})
        self.assertIn('already running: open http://localhost:8766', str(stopped.code))

    def test_run_finds_ktvibes_past_a_free_port(self):
        # KTVibes moved to 8767 while 8766 was busy; 8766 has been freed since.
        stopped = self.run_with_ports(busy={8765, 8767}, ktvibes={8767: True}, last=8767)
        self.assertIn('already running: open http://localhost:8767', str(stopped.code))

    def test_run_counts_a_slow_answer_on_the_last_port_as_ktvibes(self):
        # Busy preparing a song, KTVibes may take longer than the check waits.
        stopped = self.run_with_ports(busy={8765}, ktvibes={8765: None}, last=8765)
        self.assertIn('already running: open http://localhost:8765', str(stopped.code))
        # A port recorded long ago and free now is no reason to stop.
        self.assertEqual(self.run_with_ports(busy=(), last=8770), 8765)

    def test_run_keeps_the_port_a_remote_url_names(self):
        # The QR code shows KTVIBES_REMOTE_URL as given; moving ports would send phones elsewhere.
        stopped = self.run_with_ports(busy={8765}, env={'KTVIBES_REMOTE_URL': 'http://10.0.0.5:8765'})
        self.assertIn('Port 8765 is already in use', str(stopped.code))
        self.assertIn('set KTVIBES_PORT to a free port (and KTVIBES_REMOTE_URL to match)', str(stopped.code))

    def test_ktvibes_check_survives_programs_that_do_not_speak_http(self):
        from contextlib import suppress
        import socket
        import threading
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        def serve():
            with suppress(OSError):
                while True:
                    conn, _ = listener.accept()
                    conn.sendall(b'SSH-2.0-OpenSSH_9.0\r\n')
                    conn.close()
        threading.Thread(target=serve, daemon=True).start()
        try:
            self.assertIs(self.main.is_ktvibes(listener.getsockname()[1]), False)
        finally:
            listener.close()

    def test_ktvibes_check_ignores_http_proxy(self):
        import http.server
        import threading
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = b'{"upcoming": []}'
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with patch.dict('os.environ', {'http_proxy': 'http://127.0.0.1:9', 'no_proxy': ''}):
                self.assertTrue(self.main.is_ktvibes(server.server_address[1]))
        finally:
            server.shutdown()
            server.server_close()

    def test_run_refuses_a_chosen_port_another_program_holds(self):
        stopped = self.run_with_ports(busy={8765}, env={'KTVIBES_PORT': '8765'})
        self.assertIn('Port 8765 is already in use', str(stopped.code))

    def test_browser_opens_once_ktvibes_answers(self):
        # A large cache can take a while to load; the page must not open on a refused connection,
        # nor on another program that happens to hold the port (an old dev server did).
        import io
        import urllib.request
        page = lambda body: Mock(__enter__=lambda self: io.BytesIO(body), __exit__=lambda *a: None)
        answers = iter([OSError('refused'), page(b'<html>someone else</html>'), page(b'{"upcoming": []}')])
        def urlopen(url, timeout):
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer
        with patch.object(urllib.request, 'build_opener', return_value=Mock(open=urlopen)), patch('time.sleep') as sleep, patch('webbrowser.open') as opened:
            self.main.open_browser()
        self.assertEqual(sleep.call_count, 2)
        opened.assert_called_once_with(f'http://127.0.0.1:{self.main.PORT}')

    def test_unicode_input_validation_and_static_pages(self):
        for route in ('/', '/tv', '/remote', '/static/tv.js', '/api/qr.svg'):
            self.assertEqual(self.client.get(route).status_code, 200)
        song = {'id': 'abcdefghijk', 'artist': '周杰倫', 'title': '晴天 / 좋은 날'}
        response = self.client.post('/api/queue', json=song)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()['title'], song['title'])
        self.assertEqual(self.client.post('/api/queue', json={**song, 'id': '../secret'}).status_code, 422)
        self.assertEqual(self.client.post('/api/queue', json={**song, 'artist': '  '}).status_code, 422)

    def test_media_range_and_allowlist(self):
        folder = Path(self.temp.name) / 'abcdefghijk'
        folder.mkdir()
        (folder / 'video.mp4').write_bytes(b'0123456789')
        response = self.client.get('/media/abcdefghijk/video.mp4', headers={'Range': 'bytes=2-5'})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.content, b'2345')
        self.assertEqual(response.headers['content-type'], 'video/mp4')
        self.assertEqual(self.client.get('/media/abcdefghijk/meta.json').status_code, 404)
        (folder / 'vocals.flac').write_bytes(b'fLaC')
        self.assertEqual(self.client.get('/media/abcdefghijk/vocals').headers['content-type'], 'audio/flac')
        (folder / 'vocals.opus').write_bytes(b'OggS')
        self.assertEqual(self.client.get('/media/abcdefghijk/vocals').headers['content-type'], 'audio/ogg')
        self.assertEqual(self.client.get('/media/abcdefghijk/vocals.flac').status_code, 404)

    def test_websocket_controls(self):
        with self.client.websocket_connect('/ws?role=tv') as tv:
            first = tv.receive_json()
            self.assertTrue(first['player_connected'])
            self.assertRegex(first['build'], r'^[0-9a-f]{12}$')  # pages reload when this changes
            tv.send_json({'action': 'vocal', 'value': .6})
            self.assertEqual(tv.receive_json()['vocal'], .6)
            tv.send_json({'action': 'offset', 'delta': .5})
            self.assertEqual(tv.receive_json()['offset'], .5)
            tv.send_json({'action': 'pause'})
            self.assertFalse(tv.receive_json()['playing'])
            tv.send_json({'action': 'vocal', 'value': 'NaN'})
            self.assertEqual(tv.receive_json()['type'], 'error')

    def test_reactions_reach_only_the_tv(self):
        with self.client.websocket_connect('/ws?role=tv') as tv:
            tv.receive_json()
            with self.client.websocket_connect('/ws?role=remote') as remote:
                tv.receive_json()
                remote.receive_json()
                revision = self.main.state.revision
                remote.send_json({'action': 'react', 'value': '🔥'})
                self.assertEqual(tv.receive_json(), {'type': 'react', 'value': '🔥'})
                self.assertEqual(self.main.state.revision, revision)  # no broadcast, nothing saved
                remote.send_json({'action': 'react', 'value': '💩'})
                self.assertEqual(remote.receive_json()['message'], 'Unknown reaction')

    def test_a_second_tv_page_watches_until_its_sound_is_on(self):
        with self.client.websocket_connect('/ws?role=tv') as old:
            old.receive_json()
            old.send_json({'action': 'audio', 'value': True})
            self.assertTrue(old.receive_json()['player_audio'])
            with self.client.websocket_connect('/ws?role=tv') as new:
                self.assertTrue(new.receive_json()['standby'])
                seen = old.receive_json()
                self.assertTrue(seen['player_audio'])  # opening the page changes nothing for the room
                self.assertNotIn('standby', seen)
                new.send_json({'action': 'audio', 'value': True})
                self.assertEqual(old.receive_json(), {'type': 'replaced'})
                self.assertTrue(old.receive_json()['standby'])
                seen = new.receive_json()
                self.assertTrue(seen['player_audio'])
                self.assertNotIn('standby', seen)
            # The TV left behind has the stage again once the other is gone, silent until its sound is turned on.
            old.send_json({'action': 'pause'})
            seen = old.receive_json()
            self.assertNotIn('standby', seen)
            self.assertTrue(seen['player_connected'])
            self.assertFalse(seen['player_audio'])

    def choose(self, video_id, timed=None):
        async def record(record_id):
            return {'id': record_id, 'syncedLyrics': '[00:10.00]New words'}
        timed = timed or (lambda folder, raw, path, lines, progress: lines)
        with patch.object(self.main.lyrics, 'record', record), patch.object(self.main.worker, 'timed_lyrics', timed):
            return self.client.post(f'/api/songs/{video_id}/lyrics', json={'id': 7})

    def song(self, video_id, status, **details):
        import json
        folder = Path(self.temp.name) / video_id
        folder.mkdir()
        (folder / 'meta.json').write_text(json.dumps({'artist': 'A', 'title': 'T', 'duration': 100}), encoding='utf-8')
        (folder / 'lyrics.lrc').write_text('[00:10.00]Old words', encoding='utf-8')
        return {**self.main.state.entry(video_id, 'A', 'T'), 'status': status, 'duration': 100, 'offset': 2,
                'lyrics': [{'t': 10, 'text': 'Old words'}], **details}

    def test_chosen_lyrics_reach_a_song_ready_in_the_queue(self):
        item = self.song('aaaaaaaaaaa', 'ready')
        self.main.state.current = self.song('bbbbbbbbbbb', 'ready')
        self.main.state.upcoming = [item]
        during = []
        def timed(folder, raw, path, lines, progress):
            during.append(item['relyric'])
            return lines
        self.assertEqual(self.choose('aaaaaaaaaaa', timed).json(), {'saved': 7, 'applied': 'queue'})
        self.assertEqual(item['lyrics'][0]['text'], 'New words')
        self.assertEqual(item['offset'], 0)
        self.assertEqual(during, [7])  # screens can show the change under way
        self.assertNotIn('relyric', item)
        self.assertEqual(self.choose('bbbbbbbbbbb').json()['applied'], 'stage')
        self.assertEqual(self.main.state.current['lyrics_rev'], 1)

    def test_lyrics_that_cannot_be_applied_leave_the_old_ones(self):
        item = self.song('aaaaaaaaaaa', 'ready')
        self.main.state.upcoming = [item]
        def broken(*args):
            raise OSError('unreadable')
        with self.assertLogs('ktvibes.worker', 'ERROR'):
            response = self.choose('aaaaaaaaaaa', broken)
        self.assertEqual(response.status_code, 500)
        self.assertIn('old ones are still in place', response.json()['detail'])
        self.assertEqual(item['lyrics'][0]['text'], 'Old words')
        self.assertNotIn('relyric', item)
        self.assertIn('Old words', (Path(self.temp.name) / 'aaaaaaaaaaa' / 'lyrics.lrc').read_text(encoding='utf-8'))
        item['status'] = 'syncing'  # the worker holds the old lyrics and would put them back
        self.assertEqual(self.choose('aaaaaaaaaaa').status_code, 409)

    def test_remote_url_uses_configured_port(self):
        with patch.object(self.main, 'PORT', 9999), patch.dict('os.environ', {'KTVIBES_REMOTE_URL': ''}):
            self.assertTrue(self.main.remote_url().endswith(':9999/remote'))
        for configured in ('http://pc:8765', 'http://pc:8765/', 'http://pc:8765/remote'):
            with patch.dict('os.environ', {'KTVIBES_REMOTE_URL': configured}):
                self.assertEqual(self.main.remote_url(), 'http://pc:8765/remote')

    def test_search_marks_prepared_songs(self):
        folder = Path(self.temp.name) / 'aaaaaaaaaaa'
        folder.mkdir()
        (folder / 'meta.json').write_text('{"artist": "Joji", "title": "Glimpse of Us"}', encoding='utf-8')
        (folder / 'no_vocals.wav').touch()
        (folder / 'vocals.wav').touch()
        results = [{'id': 'aaaaaaaaaaa'}, {'id': 'bbbbbbbbbbb'}]
        with patch.object(self.main.youtube, 'search', return_value=results):
            found = self.client.get('/api/search', params={'q': 'joji'}).json()
        self.assertEqual([r['cached'] for r in found], [True, False])

    def test_remote_offers_every_guide_mode(self):
        from ktvibes.queue import GUIDES
        page = self.client.get('/remote').text
        for mode in GUIDES:
            self.assertIn(f'data-value="{mode}"', page)

    def test_search_pages(self):
        with patch.object(self.main.youtube, 'search', return_value=[]) as search:
            self.assertEqual(self.client.get('/api/search', params={'q': '晴天', 'page': 2}).status_code, 200)
            search.assert_called_once_with('晴天', 2)
            self.assertEqual(self.client.get('/api/search', params={'q': 'x', 'page': 10}).status_code, 422)


class PlayNextTests(unittest.IsolatedAsyncioTestCase):
    """State.add_next, behind the remote's play-next key and Classic's 우선예약 (kept here, beside its endpoint)."""
    async def test_add_next_adds_at_the_front_or_moves_the_waiting_copy(self):
        from ktvibes.queue import State
        state = State()
        one = await state.add('aaaaaaaaaaa', 'A', 'One')
        two = await state.add('bbbbbbbbbbb', 'B', 'Two')
        self.assertIs(await state.add_next('bbbbbbbbbbb', 'B', 'Two'), two)
        self.assertEqual(state.upcoming, [two, one])
        self.assertIs(await state.add_next('bbbbbbbbbbb', 'B', 'Two'), two)  # already next: nothing changes
        self.assertEqual(state.upcoming, [two, one])
        three = await state.add_next('ccccccccccc', 'C', 'Three')
        self.assertEqual(state.upcoming, [three, two, one])
        with self.assertRaisesRegex(ValueError, 'already in the queue'):
            await state.add('aaaaaaaaaaa', 'A', 'One')  # plain add still refuses a duplicate

    async def test_a_ready_song_moved_next_starts_on_an_empty_stage(self):
        from ktvibes.queue import State
        state = State()
        slow = await state.add('aaaaaaaaaaa', 'A', 'Still downloading')
        ready = await state.add('bbbbbbbbbbb', 'B', 'Ready')
        ready['status'], ready['duration'] = 'ready', 100
        state.promote()
        self.assertIsNone(state.current)  # the stage waits for the first song in line
        await state.add_next('bbbbbbbbbbb', 'B', 'Ready')
        self.assertIs(state.current, ready)
        self.assertEqual(state.upcoming, [slow])

    async def test_add_next_refuses_the_song_on_stage_and_requeues_a_failed_one(self):
        from ktvibes.queue import State
        state = State()
        song = await state.add('aaaaaaaaaaa', 'A', 'One')
        song['status'] = 'ready'
        state.promote()
        self.assertIs(state.current, song)
        with self.assertRaisesRegex(ValueError, 'already in the queue'):
            await state.add_next('aaaaaaaaaaa', 'A', 'One')
        failed = await state.add('bbbbbbbbbbb', 'B', 'Two')
        failed['status'] = 'error'
        fresh = await state.add_next('bbbbbbbbbbb', 'B', 'Two')
        self.assertIsNot(fresh, failed)
        self.assertEqual(state.upcoming, [fresh, failed])

    async def test_reserve_next_moves_a_song_already_reserved(self):
        import json
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp)
            for video_id, number in [('aaaaaaaaaaa', 10001), ('bbbbbbbbbbb', 10002)]:
                (cache / video_id).mkdir()
                (cache / video_id / 'meta.json').write_text(json.dumps({'artist': 'IU', 'title': video_id, 'number': number}), encoding='utf-8')
            from ktvibes.queue import State
            state = State()
            state.path = cache / 'queue.json'
            await state.control({'action': 'reserve', 'number': 10001})
            await state.control({'action': 'reserve', 'number': 10002})
            await state.control({'action': 'reserve', 'number': 10002, 'next': True})  # 우선예약 on a reserved number
            self.assertEqual([(i['id'], i['number']) for i in state.upcoming], [('bbbbbbbbbbb', 10002), ('aaaaaaaaaaa', 10001)])
            with self.assertRaisesRegex(ValueError, 'already in the queue'):
                await state.control({'action': 'reserve', 'number': 10001})

    async def test_promoted_song_starts_playing_even_after_previous_song_was_paused(self):
        from ktvibes.queue import State
        state = State()
        a = await state.add('aaaaaaaaaaa', 'A', 'One')
        a['status'] = 'ready'
        state.promote()
        self.assertIs(state.current, a)
        self.assertTrue(state.playing)

        await state.control({'action': 'pause'})
        self.assertFalse(state.playing)
        await state.control({'action': 'skip'})
        self.assertIsNone(state.current)

        b = await state.add_next('bbbbbbbbbbb', 'B', 'Two')
        b['status'] = 'ready'
        state.promote()
        self.assertIs(state.current, b)
        self.assertTrue(state.playing)

        await state.control({'action': 'pause'})
        self.assertFalse(state.playing)
        c = await state.add('ccccccccccc', 'C', 'Three')
        c['status'] = 'ready'
        await state.control({'action': 'skip'})
        self.assertIs(state.current, c)
        self.assertTrue(state.playing)

        await state.control({'action': 'pause'})
        self.assertFalse(state.playing)
        await state.control({'action': 'skip'})
        self.assertIsNone(state.current)
        await state.add('ddddddddddd', 'D', 'Four')
        e = await state.add('eeeeeeeeeee', 'E', 'Five')
        e['status'] = 'ready'
        await state.add_next('eeeeeeeeeee', 'E', 'Five')
        self.assertIs(state.current, e)
        self.assertTrue(state.playing)


class LyricsAvailabilityApiTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        import ktvibes.main as main
        self.main = main
        self.temp = tempfile.TemporaryDirectory()
        self.cache = patch.object(main, 'CACHE', Path(self.temp.name))
        self.cache.start()
        self.client = TestClient(main.app)
        main.state.current = None
        main.state.upcoming = []

    def tearDown(self):
        self.main.state.current = None
        self.main.state.upcoming = []
        self.cache.stop()
        self.temp.cleanup()

    def test_config_exposes_capabilities_and_search_lyrics_status_caches_local(self):
        import json
        import time
        from ktvibes import worker
        cache = Path(self.temp.name)
        synced_dir = cache / 'aaaaaaaaaaa'
        synced_dir.mkdir()
        (synced_dir / 'lyrics.lrc').write_text('[00:01.00]Hello', encoding='utf-8')
        miss_dir = cache / 'bbbbbbbbbbb'
        miss_dir.mkdir()
        (miss_dir / 'meta.json').write_text(json.dumps({
            'artist': 'B', 'title': 'Miss', 'duration': 200,
            'lyrics_version': worker.LYRICS_VERSION,
            'lyrics_checked': time.time(),
            'lyrics_status': 'instrumental',
        }), encoding='utf-8')

        with patch.object(self.main.align, 'is_gpu', return_value=True), \
             patch.object(self.main.align, 'can_transcribe', return_value=True), \
             patch.object(self.main.align, 'auto_transcribe', return_value=True):
            cfg = self.client.get('/api/config').json()
        self.assertTrue(cfg['gpu'])
        self.assertTrue(cfg['can_transcribe'])
        self.assertTrue(cfg['auto_transcribe'])

        probed = []
        async def fake_probe(artist, title, duration, hints=()):
            probed.append((artist, title, duration))
            return 'plain'

        with patch.object(self.main.lyrics, 'probe', side_effect=fake_probe):
            res = self.client.post('/api/search/lyrics-status', json={'items': [
                {'id': 'aaaaaaaaaaa', 'artist': 'A', 'title': 'Synced', 'duration': 180},
                {'id': 'bbbbbbbbbbb', 'artist': 'B', 'title': 'Miss', 'duration': 200},
                {'id': 'ccccccccccc', 'artist': 'C', 'title': 'Plain', 'duration': 210},
            ]})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['statuses'], {'aaaaaaaaaaa': 'synced', 'bbbbbbbbbbb': 'instrumental', 'ccccccccccc': 'plain'})
        self.assertEqual(probed, [('C', 'Plain', 210.0)])

    def test_queued_lyrics_picker_plain_choose_and_transcribe_endpoints(self):
        import json
        from ktvibes.queue import State

        queued = self.client.post('/api/queue', json={'id': 'qqqqqqqqqqq', 'artist': 'A', 'title': 'Queued', 'duration': 180, 'source_title': 'A - Queued'}).json()
        self.assertEqual(queued['duration'], 180.0)
        synced_rec = {'id': 5, 'trackName': 'Queued', 'artistName': 'A', 'duration': 180, 'syncedLyrics': '[00:05.00]Hello'}
        plain_rec = {'id': 6, 'trackName': 'Queued', 'artistName': 'A', 'duration': 180, 'syncedLyrics': None, 'plainLyrics': 'Line one\nLine two', 'instrumental': False}
        async def fake_candidates(*args, **kwargs):
            return [synced_rec, plain_rec]
        async def fake_record(rid):
            return synced_rec if rid == 5 else plain_rec
        with patch.object(self.main.lyrics, 'candidates', side_effect=fake_candidates):
            opts = self.client.get('/api/songs/qqqqqqqqqqq/lyrics').json()
        self.assertEqual([(o['id'], o['synced']) for o in opts], [(5, True), (6, False)])
        with patch.object(self.main.lyrics, 'record', side_effect=fake_record):
            chosen = self.client.post('/api/songs/qqqqqqqqqqq/lyrics', json={'id': 5})
        self.assertEqual(chosen.status_code, 200)
        self.assertEqual(chosen.json(), {'saved': 5, 'applied': 'queue'})
        self.assertEqual(self.main.state.upcoming[0]['lyrics_status'], 'synced')

        folder = Path(self.temp.name) / 'rrrrrrrrrrr'
        folder.mkdir()
        (folder / 'meta.json').write_text(json.dumps({'artist': 'A', 'title': 'Ready', 'duration': 180}), encoding='utf-8')
        (folder / 'vocals.opus').touch()
        item = State.entry('rrrrrrrrrrr', 'A', 'Ready')
        item.update(status='ready', duration=180)
        self.main.state.current = item

        def fake_timed_plain(f, plain_raw, vocals, progress=None):
            return '[00:01.00]Line one', [{'t': 1.0, 'text': 'Line one', 'units': [['Line one', 1.0, 2.0]]}]
        with patch.object(self.main.lyrics, 'record', side_effect=fake_record), \
             patch.object(self.main.worker, 'timed_plain_lyrics', side_effect=fake_timed_plain):
            plain_resp = self.client.post('/api/songs/rrrrrrrrrrr/lyrics', json={'id': 6})
        self.assertEqual(plain_resp.status_code, 200)
        self.assertEqual(plain_resp.json(), {'saved': 6, 'applied': 'stage'})
        self.assertEqual(item['lyrics_source'], 'plain')
        self.assertEqual(item['lyrics'][0]['text'], 'Line one')

        with patch.object(self.main.align, 'can_transcribe', return_value=False):
            self.assertEqual(self.client.post('/api/songs/rrrrrrrrrrr/lyrics/transcribe').status_code, 400)

        with patch.object(self.main.align, 'can_transcribe', return_value=True), \
             patch.object(self.main.worker, 'transcribe_song_lyrics', side_effect=ValueError('instrumental')):
            self.assertEqual(self.client.post('/api/songs/rrrrrrrrrrr/lyrics/transcribe').status_code, 422)

        def fake_transcribe(f, progress=None):
            (f / 'lyrics.lrc').write_text('[00:02.00]AI line', encoding='utf-8')
            return '[00:02.00]AI line', [{'t': 2.0, 'text': 'AI line', 'units': [['AI line', 2.0, 3.0]]}]
        with patch.object(self.main.align, 'can_transcribe', return_value=True), \
             patch.object(self.main.worker, 'transcribe_song_lyrics', side_effect=fake_transcribe):
            ai_resp = self.client.post('/api/songs/rrrrrrrrrrr/lyrics/transcribe')
        self.assertEqual(ai_resp.status_code, 200)
        self.assertEqual(ai_resp.json(), {'applied': 'stage', 'lines': 1})
        self.assertEqual(item['lyrics_source'], 'ai')
        self.assertEqual(item['lyrics'][0]['text'], 'AI line')

        # Lyrics picker includes the active AI-generated version on default lookup, not on manual search.
        async def empty_candidates(*args, **kwargs):
            return []
        async def empty_search(*args, **kwargs):
            return []
        with patch.object(self.main.lyrics, 'candidates', side_effect=empty_candidates):
            ai_opts = self.client.get('/api/songs/rrrrrrrrrrr/lyrics').json()
        self.assertEqual(len(ai_opts), 1)
        self.assertEqual(ai_opts[0]['id'], 'ai')
        self.assertEqual(ai_opts[0]['source'], 'ai')
        self.assertTrue(ai_opts[0]['current'])
        self.assertEqual(ai_opts[0]['lines'], 1)
        self.assertEqual(ai_opts[0]['preview'], ['AI line'])
        with patch.object(self.main.lyrics, 'search', side_effect=empty_search):
            q_opts = self.client.get('/api/songs/rrrrrrrrrrr/lyrics', params={'q': 'Ready'}).json()
        self.assertEqual(q_opts, [])
