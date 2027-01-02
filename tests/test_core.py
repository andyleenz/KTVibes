import asyncio
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
import unittest.mock
from unittest.mock import patch
from ktvibes.lyrics import parse_lrc
from ktvibes.youtube import is_music, parse_title
from ktvibes.queue import State

class LyricsTests(unittest.TestCase):
    def test_unicode_multistamp_and_offset(self):
        self.assertEqual(parse_lrc('[ar:周杰倫]\n[offset:-500]\n[00:02.50][00:04.000]你好 안녕\n[00:01.00]'),
                         [{'t': .5, 'text': ''}, {'t': 2.0, 'text': '你好 안녕'}, {'t': 3.5, 'text': '你好 안녕'}])

    def test_title_metadata_preserves_original_script(self):
        self.assertEqual(parse_title('周杰倫 - 晴天 (Official MV)'), {'artist': '周杰倫', 'title': '晴天'})
        self.assertEqual(parse_title('아이유 - 좋은 날 (Official Audio)'), {'artist': '아이유', 'title': '좋은 날'})
        self.assertEqual(parse_title('周杰倫 Jay Chou【晴天 Sunny Day】-Official Music Video'), {'artist': '周杰倫 Jay Chou', 'title': '晴天 Sunny Day'})
        self.assertEqual(parse_title('봄날', '방탄소년단 - Topic'), {'artist': '방탄소년단', 'title': '봄날'})
        self.assertEqual(parse_title('卓文萱 Genie Chuo&曹格 Gary Chaw【梁山伯與茱麗葉】華視偶像劇「戀愛女王」片尾曲', '滾石唱片 ROCK RECORDS'),
                         {'artist': '卓文萱 Genie Chuo&曹格 Gary Chaw', 'title': '梁山伯與茱麗葉'})
        # "Song - Artist" on the artist's own channel, with a remaster tag
        self.assertEqual(parse_title('Numb (Official Music Video) [4K UPGRADE] – Linkin Park', 'Linkin Park'), {'artist': 'Linkin Park', 'title': 'Numb'})
        self.assertEqual(parse_title('Adele - Hello', 'AdeleVEVO'), {'artist': 'Adele', 'title': 'Hello'})
        self.assertEqual(parse_title('Simple Plan - Perfect // Lyrics'), {'artist': 'Simple Plan', 'title': 'Perfect'})
        self.assertEqual(parse_title('Simple Plan - Perfect (Lyrics) 🎵'), {'artist': 'Simple Plan', 'title': 'Perfect'})

class YouTubeErrorTests(unittest.TestCase):
    def test_bot_check_is_explained(self):
        from ktvibes import youtube
        error = Exception("ERROR: [youtube] kXYiU_JCYtU: Sign in to confirm you’re not a bot. Use --cookies-from-browser")
        self.assertIn('KTVIBES_COOKIES_FROM_BROWSER', youtube.explain(error))
        self.assertEqual(youtube.explain(Exception('HTTP Error 404')), 'HTTP Error 404')
        with unittest.mock.patch.dict('os.environ', {'KTVIBES_COOKIES_FROM_BROWSER': 'firefox'}):
            self.assertEqual(youtube.base_options()['cookiesfrombrowser'], ('firefox',))

class MusicFilterTests(unittest.TestCase):
    def test_keeps_songs_and_drops_other_videos(self):
        self.assertTrue(is_music('BTS - Dynamite (Official MV)', 223))
        self.assertTrue(is_music('晴天', None))
        for title in ('BTS Dynamite Reaction!!', 'Dynamite Dance Practice', 'Dynamite (Instrumental)', 'Pink Venom #shorts'):
            self.assertFalse(is_music(title, 200), title)
        self.assertFalse(is_music('周杰倫最好聽的20首歌曲', 4000))
        self.assertFalse(is_music('Intro', 30))

class QueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_guide_cycles_only_through_modes_with_content(self):
        state = State()
        a = await state.add('abcdefghijk', 'IU', '좋은 날')
        a['status'], a['duration'] = 'ready', 100
        a['lyrics'] = [{'t': 0, 'text': '좋은', 'units': [['좋', 0, 1, 'jo', ''], ['은', 1, 2, 'eun', '']]}]
        state.promote()
        self.assertEqual(state.guides(), ['off', 'latin'])
        await state.control({'action': 'guide', 'value': 'cycle'})
        self.assertEqual(state.guide, 'off')
        await state.control({'action': 'guide', 'value': 'cycle'})
        self.assertEqual(state.guide, 'latin')
        with self.assertRaises(ValueError):
            await state.control({'action': 'guide', 'value': 'klingon'})
        state.guide = 'hangul'  # a mode this Korean song has nothing for
        await state.control({'action': 'guide', 'value': 'cycle'})
        self.assertEqual(state.guide, 'latin')

    async def test_kana_guide_falls_back_for_a_song_without_kana(self):
        state = State()
        japanese = await state.add('abcdefghijk', 'Aimer', '残響散歌')
        korean = await state.add('bbbbbbbbbbb', 'IU', '좋은 날')
        japanese['lyrics'] = [{'t': 0, 'text': '残響', 'units': [['残', 0, 1, 'zan', '', '', 'ざんきょう', 0], ['響', 1, 2, 'kyou', '', '', '', 0]]}]
        korean['lyrics'] = [{'t': 0, 'text': '좋은', 'units': [['좋', 0, 1, 'jo', ''], ['은', 1, 2, 'eun', '']]}]
        for item in (japanese, korean):
            item['status'], item['duration'] = 'ready', 100
        state.guide = 'kana'
        state.promote()
        self.assertEqual((state.guide, state.guides()), ('kana', ['off', 'latin', 'kana']))
        state.advance()
        self.assertEqual((state.current['id'], state.guide), ('bbbbbbbbbbb', 'latin'))

    async def test_a_song_without_lyrics_keeps_the_chosen_guide(self):
        state = State()
        instrumental = await state.add('abcdefghijk', 'Band', 'Interlude')
        korean = await state.add('bbbbbbbbbbb', 'IU', '좋은 날')
        korean['lyrics'] = [{'t': 0, 'text': 'love', 'units': [['love', 0, 1, '', '러브']]}]
        for item in (instrumental, korean):
            item['status'], item['duration'] = 'ready', 100
        state.guide = 'hangul'
        state.promote()
        self.assertEqual(state.guide, 'hangul')  # nothing to show here, but the room still wants Hangul
        state.advance()
        self.assertEqual((state.current['id'], state.guide), ('bbbbbbbbbbb', 'hangul'))

    async def test_breather_only_between_songs(self):
        import time
        state = State()
        first = await state.add('abcdefghijk', 'A', 'First')
        first['status'] = 'ready'
        state.promote()
        # From an empty stage the song starts at once; its intro carries the title card.
        self.assertLessEqual(state.transition_until, time.time())
        second = await state.add('bbbbbbbbbbb', 'B', 'Second')
        second['status'] = 'ready'
        await state.control({'action': 'skip'})
        self.assertIs(state.current, second)
        self.assertAlmostEqual(state.transition_until - time.time(), 4, delta=0.5)
        # A song that was still preparing when the last one ended starts without a pause once ready.
        await state.control({'action': 'skip'})
        third = await state.add('ccccccccccc', 'C', 'Third')
        state.transition_until = 0
        third['status'] = 'ready'
        state.promote()
        self.assertLessEqual(state.transition_until, time.time())

    async def test_classic_breather_leaves_room_for_the_score(self):
        import time
        state = State()
        await state.control({'action': 'theme', 'value': 'classic'})
        songs = []
        for vid in ('abcdefghijk', 'bbbbbbbbbbb', 'ccccccccccc'):
            song = await state.add(vid, 'A', vid)
            song['status'] = 'ready'
            songs.append(song)
        state.promote()
        # A song sung to the end: the score (5 s) shows, then the 예약곡 board (4 s).
        await state.control({'action': 'ended', 'key': songs[0]['key']})
        self.assertIs(state.current, songs[1])
        self.assertAlmostEqual(state.transition_until - time.time(), 9, delta=0.5)
        # A skipped song gets no score, so only the board.
        await state.control({'action': 'skip'})
        self.assertAlmostEqual(state.transition_until - time.time(), 4, delta=0.5)

    async def test_seek_and_lyric_scale_are_clamped(self):
        state = State()
        with self.assertRaises(ValueError):
            await state.control({'action': 'seek', 'position': 5})
        a = await state.add('abcdefghijk', 'A', 'First')
        a['status'], a['duration'] = 'ready', 100
        state.promote()
        await state.control({'action': 'seek', 'position': 500})
        self.assertEqual((state.position, state.seek_id), (100, 1))
        await state.control({'action': 'lyric_scale', 'value': 9})
        self.assertEqual(state.lyric_scale, 2.5)
        await state.control({'action': 'music', 'value': -1})
        self.assertEqual(state.music, 0)
        await state.control({'action': 'speed', 'value': 3})
        self.assertEqual(state.speed, 1.5)
        await state.control({'action': 'key', 'value': -9})
        self.assertEqual(state.key, -6)

    async def test_display_settings_take_known_values_or_cycle(self):
        state = State()
        await state.control({'action': 'video_mode', 'value': 'blur'})
        await state.control({'action': 'lyric_mode', 'value': 'two'})
        self.assertEqual((state.video_mode, state.lyric_mode), ('blur', 'two'))
        await state.control({'action': 'video_mode', 'value': 'cycle'})
        self.assertEqual(state.video_mode, 'hide')
        with self.assertRaises(ValueError):
            await state.control({'action': 'lyric_mode', 'value': 'sideways'})
        self.assertEqual(state.snapshot()['lyric_mode'], 'two')

    async def test_duplicates_rejected_until_song_leaves_stage(self):
        state = State()
        a = await state.add('abcdefghijk', 'A', 'First')
        with self.assertRaises(ValueError):
            await state.add('abcdefghijk', 'A', 'Again')
        a['status'] = 'ready'
        state.promote()
        self.assertIs(state.current, a)
        self.assertIn('abcdefghijk', state.played)
        await state.control({'action': 'offset', 'delta': .5})
        await state.control({'action': 'skip'})
        self.assertIsNone(state.current)
        self.assertEqual(state.offset, 0)
        b = await state.add('abcdefghijk', 'A', 'Encore')
        self.assertNotEqual(a['key'], b['key'])

    async def test_queue_and_history_survive_restart(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'queue.json'
            state = State()
            state.restore(path, seed=lambda: {'zzzzzzzzzzz': 1.0})
            self.assertEqual(state.played, {'zzzzzzzzzzz': 1.0})
            a = await state.add('abcdefghijk', '周杰倫', '晴天')
            await state.add('12345678901', '아이유', '좋은 날')
            a['status'] = 'ready'
            state.promote()
            await state.control({'action': 'seek', 'position': 0})
            state.position = 42.5
            await state.broadcast()
            again = State()
            again.restore(path, seed=lambda: self.fail('history should come from the file'))
            self.assertEqual([(i['id'], i['title'], i['status']) for i in again.upcoming],
                             [('abcdefghijk', '晴天', 'queued'), ('12345678901', '좋은 날', 'queued')])
            again.upcoming[0]['status'] = 'ready'
            again.promote()
            self.assertEqual(again.current['title'], '晴天')
            self.assertEqual(again.position, 42.5)
            self.assertIn('zzzzzzzzzzz', again.played)

    async def test_order_waits_for_first_and_skips_error(self):
        state = State()
        a = await state.add('abcdefghijk', 'A', 'First')
        b = await state.add('12345678901', 'B', 'Second')
        b['status'] = 'ready'
        state.promote()
        self.assertIsNone(state.current)
        a['status'] = 'error'
        state.promote()
        self.assertIs(state.current, b)
        self.assertEqual(state.upcoming, [a])

    async def test_removed_inflight_item_cannot_return(self):
        state = State()
        a = await state.add('abcdefghijk', 'A', 'First')
        a['status'] = 'separating'
        await state.control({'action': 'remove', 'key': a['key']})
        a['status'] = 'ready'
        state.promote()
        self.assertIsNone(state.current)

    async def test_stale_ended_and_wrong_player_do_not_advance(self):
        state = State()
        a = await state.add('abcdefghijk', 'A', 'First')
        a['status'] = 'ready'
        state.promote()
        state.player = object()
        await state.control({'action': 'ended', 'key': a['key']}, object())
        await state.control({'action': 'ended', 'key': 'stale'}, state.player)
        self.assertIs(state.current, a)
        await state.control({'action': 'ended', 'key': a['key']}, state.player)
        self.assertIsNone(state.current)

    async def test_reorder_requires_current_members(self):
        state = State()
        a = await state.add('abcdefghijk', 'A', 'First')
        b = await state.add('12345678901', 'B', 'Second')
        with self.assertRaises(ValueError):
            await state.control({'action': 'reorder', 'keys': [a['key'], a['key']]})
        await state.control({'action': 'reorder', 'keys': [b['key'], a['key']]})
        self.assertEqual(state.upcoming, [b, a])

    async def test_removal_can_be_undone_in_place(self):
        state = State()
        a = await state.add('abcdefghijk', 'A', 'First')
        b = await state.add('12345678901', 'B', 'Second')
        await state.control({'action': 'remove', 'key': a['key']})
        self.assertEqual(state.undo['item']['title'], 'First')
        await state.control({'action': 'undo'})
        self.assertEqual(state.upcoming, [a, b])
        with self.assertRaises(ValueError):
            await state.control({'action': 'undo'})
        await state.control({'action': 'remove', 'key': a['key']})
        await state.add('abcdefghijk', 'A', 'Again')
        with self.assertRaises(ValueError):  # the song was queued again meanwhile
            await state.control({'action': 'undo'})

    async def test_undone_removal_is_prepared_again(self):
        # Its download may have been deleted between the removal and the undo.
        state = State()
        a = await state.add('abcdefghijk', 'A', 'First')
        await state.add('12345678901', 'B', 'Second')
        a.update(status='ready', lyrics=[{'t': 1, 'text': 'x'}])
        state.upcoming.reverse()
        await state.control({'action': 'remove', 'key': a['key']})
        await state.control({'action': 'undo'})
        self.assertEqual((state.upcoming[1]['status'], state.upcoming[1]['lyrics']), ('queued', []))

    async def test_two_phones_skipping_one_song_skip_only_that_song(self):
        state = State()
        songs = [await state.add(c * 11, c, c) for c in 'abc']
        for song in songs:
            song['status'] = 'ready'
        state.promote()
        skip = {'action': 'skip', 'key': songs[0]['key']}
        await state.control(skip)
        await state.control(skip)
        self.assertIs(state.current, songs[1])

    async def test_failed_song_can_be_retried(self):
        state = State()
        a = await state.add('abcdefghijk', 'A', 'First')
        a['status'], a['error'] = 'error', 'HTTP 403'
        await state.control({'action': 'retry', 'key': a['key']})
        self.assertEqual((a['status'], a['error']), ('queued', None))

    async def test_lyrics_go_to_each_tv_once_per_song(self):
        class Socket:
            def __init__(self):
                self.sent = []
            async def send_json(self, message):
                self.sent.append(message)
        state = State()
        tv, remote = Socket(), Socket()
        state.clients = {tv: 'tv', remote: 'remote'}
        state.player = tv
        a = await state.add('abcdefghijk', 'A', 'First')
        a['status'], a['lyrics'] = 'ready', [{'t': 0, 'text': 'la'}]
        state.promote()
        await state.broadcast()
        await state.broadcast()
        self.assertEqual([m['current'].get('lyrics') for m in tv.sent[-2:]], [a['lyrics'], None])
        self.assertTrue(all('lyrics' not in (m['current'] or {}) for m in remote.sent))
        self.assertTrue(all('lyrics' not in i for m in tv.sent for i in m['upcoming']))

    async def test_audio_flag_only_from_player_and_cleared_on_disconnect(self):
        state = State()
        tv = object()
        state.player = tv
        await state.control({'action': 'audio', 'value': True}, object())
        self.assertFalse(state.snapshot()['player_audio'])
        await state.control({'action': 'audio', 'value': True}, tv)
        self.assertTrue(state.snapshot()['player_audio'])
        state.disconnect(tv)
        self.assertFalse(state.audio)

    async def test_lyric_offset_is_remembered_per_song(self):
        import json
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            state = State()
            state.restore(Path(folder) / 'queue.json')
            (Path(folder) / 'abcdefghijk').mkdir()
            meta = Path(folder) / 'abcdefghijk' / 'meta.json'
            meta.write_text(json.dumps({'title': '晴天'}), encoding='utf-8')
            a = await state.add('abcdefghijk', 'A', 'First')
            a['status'], a['offset'] = 'ready', 1.0
            state.promote()
            self.assertEqual(state.offset, 1.0)
            await state.control({'action': 'offset', 'delta': .5})
            self.assertEqual(json.loads(meta.read_text(encoding='utf-8')), {'title': '晴天', 'lyric_offset': 1.5})

    async def test_classic_room_timer_holds_the_next_song_until_time_is_added(self):
        state = State()
        clock = unittest.mock.patch('ktvibes.queue.time.time')
        now = clock.start()
        self.addCleanup(clock.stop)
        now.return_value = 1000.0
        state.lyric_mode = 'scroll'
        await state.control({'action': 'theme', 'value': 'classic'})
        self.assertEqual(state.room_ends, 1000.0 + 30 * 60)
        self.assertEqual(state.lyric_mode, 'two')  # Classic is always two lines
        await state.control({'action': 'lyric_mode', 'value': 'scroll'})
        self.assertEqual(state.lyric_mode, 'two')
        now.return_value = 1100.0
        await state.control({'action': 'theme', 'value': 'classic'})  # choosing it again keeps the time
        self.assertEqual(state.room_ends, 1000.0 + 30 * 60)
        for video_id in ('aaaaaaaaaaa', 'bbbbbbbbbbb'):
            item = await state.add(video_id, 'IU', video_id)
            item['status'], item['duration'] = 'ready', 100
        state.promote()
        now.return_value = 1000.0 + 31 * 60
        self.assertTrue(state.snapshot()['time_up'])
        await state.control({'action': 'skip'})
        self.assertIsNone(state.current)  # the room's time is up
        await state.control({'action': 'add_time', 'minutes': 10})
        self.assertEqual(state.current['id'], 'bbbbbbbbbbb')
        self.assertEqual(state.room_ends, 1000.0 + 41 * 60)
        await state.control({'action': 'theme', 'value': 'default'})
        self.assertIsNone(state.room_ends)
        self.assertFalse(state.snapshot()['time_up'])
        with self.assertRaises(ValueError):
            await state.control({'action': 'add_time', 'minutes': 10})  # no timer in Default
        await state.control({'action': 'theme', 'value': 'classic'})
        self.assertEqual(state.room_ends, 1000.0 + 61 * 60)  # a fresh 30 minutes

    async def test_video_download_choice_survives_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            state, again = State(), State()
            state.path = Path(temp) / 'queue.json'
            self.assertEqual(state.snapshot()['video_download'], 'on')
            await state.control({'action': 'video_download', 'value': 'off'})
            again.restore(state.path)
            self.assertEqual(again.snapshot()['video_download'], 'off')
            with self.assertRaises(ValueError):
                await again.control({'action': 'video_download', 'value': 'maybe'})

    async def test_theme_and_room_time_survive_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'queue.json'
            state = State()
            state.path = path
            await state.control({'action': 'theme', 'value': 'classic'})
            ends = state.room_ends
            again = State()
            again.restore(path)
            self.assertEqual((again.theme, again.room_ends), ('classic', ends))
            with self.assertRaises(ValueError):
                await again.control({'action': 'add_time', 'minutes': 0})

    async def test_reserve_next_puts_the_song_first_with_its_number(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp)
            for video_id, number in [('aaaaaaaaaaa', 10001), ('bbbbbbbbbbb', 10002)]:
                (cache / video_id).mkdir()
                (cache / video_id / 'meta.json').write_text(json.dumps({'artist': 'IU', 'title': video_id, 'number': number}), encoding='utf-8')
            state = State()
            state.path = cache / 'queue.json'
            await state.control({'action': 'reserve', 'number': 10001})
            await state.control({'action': 'reserve', 'number': 10002, 'next': True})
            self.assertEqual([(i['id'], i['number']) for i in state.upcoming], [('bbbbbbbbbbb', 10002), ('aaaaaaaaaaa', 10001)])

    async def test_dial_reaches_the_tv_and_reserve_queues_by_number(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp)
            (cache / 'aaaaaaaaaaa').mkdir()
            (cache / 'aaaaaaaaaaa' / 'meta.json').write_text(json.dumps({'artist': 'IU', 'title': '좋은 날', 'number': 10001}), encoding='utf-8')
            state = State()
            state.path = cache / 'queue.json'
            state.player = tv = object()
            sent = []
            async def send(ws, message):
                sent.append((ws, message))
                return True
            state.send = send
            revision = state.revision
            await state.control({'action': 'dial', 'digits': '100'})
            self.assertEqual(sent, [(tv, {'type': 'dial', 'digits': '100'})])
            self.assertEqual(state.revision, revision)  # nothing saved or broadcast
            with self.assertRaises(ValueError):
                await state.control({'action': 'dial', 'digits': '12a'})
            await state.control({'action': 'reserve', 'number': 10001})
            self.assertEqual((state.upcoming[0]['id'], state.upcoming[0]['title']), ('aaaaaaaaaaa', '좋은 날'))
            self.assertIn((tv, {'type': 'reserved', 'number': 10001}), sent)
            with self.assertRaises(ValueError):
                await state.control({'action': 'reserve', 'number': 10001})  # already queued
            with self.assertRaisesRegex(ValueError, 'No song 10099'):
                await state.control({'action': 'reserve', 'number': 10099})
            self.assertEqual(len(state.upcoming), 1)
            # Reserving while the room's time is up queues the song but doesn't start it.
            state.theme, state.room_ends = 'classic', 1.0
            state.upcoming[0]['status'] = 'ready'
            state.promote()
            self.assertIsNone(state.current)

class WorkerRunTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_play_overlaps_lyrics_with_separation_and_timing_with_video_and_scan(self):
        import threading
        from types import SimpleNamespace
        from unittest.mock import patch
        from ktvibes import worker
        state = State()
        loop = asyncio.get_running_loop()
        lookup, timing = asyncio.Event(), asyncio.Event()
        release_audio, release_media = threading.Event(), threading.Event()

        async def fetch(*args):
            lookup.set()
            return {'raw': '[00:01]Song', 'lines': [{'t': 1, 'text': 'Song'}]}

        def separate(source, folder, progress):
            release_audio.wait(10)
            for name in worker.stems.NAMES:
                (folder / f'{name}.opus').touch()
            return 1, 2

        def timed(folder, raw, path, lines, progress):
            loop.call_soon_threadsafe(timing.set)
            return lines

        def video(*args):
            release_media.wait(10)

        def song_end(folder):
            release_media.wait(10)
            return 97

        with tempfile.TemporaryDirectory() as temp, \
             patch.object(worker, 'warm_models'), \
             patch.object(worker.youtube, 'download', return_value={'duration': 100, 'source_title': 'Original'}), \
             patch.object(worker, 'fetch_video', video), \
             patch.object(worker, 'separate', separate), \
             patch.object(worker.stems, 'song_end', song_end), \
             patch.object(worker.sf, 'info', return_value=SimpleNamespace(duration=100.25)), \
             patch.object(worker.lyrics, 'fetch', side_effect=fetch) as request, \
             patch.object(worker, 'timed_lyrics', timed):
            item = await state.add('aaaaaaaaaaa', 'A', 'Song')
            task = asyncio.create_task(worker.run(state, Path(temp)))
            try:
                await asyncio.wait_for(lookup.wait(), 3)
                self.assertEqual(item['step'], 'vocals')
                release_audio.set()
                await asyncio.wait_for(timing.wait(), 3)
                self.assertIsNone(state.current)
                release_media.set()
                async with asyncio.timeout(3):
                    while state.current is None:
                        await asyncio.sleep(.01)
                request.assert_awaited_once_with('A', 'Song', 100, ('Original',))
                self.assertEqual(item['duration'], 100.25)
                self.assertEqual(item['music_end'], 97)
            finally:
                release_audio.set()
                release_media.set()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

    async def test_a_slow_video_holds_up_neither_its_song_nor_the_next(self):
        import threading
        from types import SimpleNamespace
        from unittest.mock import patch
        from ktvibes import worker
        release, started = threading.Event(), []
        def fetch_video(video_id, folder):
            started.append(video_id)
            release.wait(10)
            (folder / 'video.mp4').touch()
        async def no_lyrics(*args):
            return {'raw': '', 'lines': []}
        async def until(done):
            async with asyncio.timeout(5):
                while not done():
                    await asyncio.sleep(.01)
        state = State()
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(worker, 'warm_models'), \
             patch.object(worker, 'fetch_video', fetch_video), \
             patch.object(worker.stems, 'ready', lambda folder: True), \
             patch.object(worker.sf, 'info', lambda path: SimpleNamespace(duration=100)), \
             patch.object(worker.lyrics, 'fetch', no_lyrics):
            task = asyncio.create_task(worker.run(state, Path(temp)))
            try:
                first = await state.add('aaaaaaaaaaa', 'A', 'First')
                second = await state.add('bbbbbbbbbbb', 'B', 'Second')
                await until(lambda: state.current is first and second['status'] == 'ready' and started)
                self.assertFalse(first['video'])
                self.assertEqual(started, ['aaaaaaaaaaa'])  # videos download one at a time
                release.set()
                await until(lambda: first['video'] and second['video'])
            finally:
                release.set()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

    async def test_no_video_is_downloaded_when_turned_off(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, Mock, patch
        from ktvibes import worker
        state = State()
        state.video_download = 'off'
        fetch_video = Mock(return_value=None)
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(worker, 'warm_models'), \
             patch.object(worker, 'fetch_video', fetch_video), \
             patch.object(worker.stems, 'ready', lambda folder: True), \
             patch.object(worker.sf, 'info', lambda path: SimpleNamespace(duration=100)), \
             patch.object(worker.lyrics, 'fetch', AsyncMock(return_value={'raw': '', 'lines': []})):
            saved = Path(temp) / 'bbbbbbbbbbb'
            saved.mkdir()
            (saved / 'video.mp4').touch()
            task = asyncio.create_task(worker.run(state, Path(temp)))
            try:
                new = await state.add('aaaaaaaaaaa', 'A', 'New')
                old = await state.add('bbbbbbbbbbb', 'B', 'Has a video')
                async with asyncio.timeout(5):
                    while old['status'] != 'ready':
                        await asyncio.sleep(.01)
                self.assertEqual((new['video'], old['video']), (False, True))
                fetch_video.assert_not_called()
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

    async def test_removed_song_stops_holding_up_the_queue(self):
        import tempfile, threading
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        from ktvibes import worker
        release = threading.Event()
        def timed(folder, raw, path, lines, progress):
            if folder.name == 'aaaaaaaaaaa':
                release.wait(2)  # slow work that outlives its song's place in the queue
            return lines
        async def no_lyrics(*args):
            return {'raw': '[00:01]x', 'lines': [{'t': 1, 'text': 'x'}]}
        state = State()
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(worker, 'warm_models'), \
             patch.object(worker, 'fetch_video', lambda *args: None), \
             patch.object(worker, 'timed_lyrics', timed), \
             patch.object(worker.stems, 'ready', lambda folder: True), \
             patch.object(worker.sf, 'info', lambda path: SimpleNamespace(duration=100)), \
             patch.object(worker.lyrics, 'fetch', no_lyrics):
            task = asyncio.create_task(worker.run(state, Path(temp)))
            try:
                slow = await state.add('aaaaaaaaaaa', 'A', 'Slow')
                for _ in range(50):
                    if slow.get('step') == 'timing':
                        break
                    await asyncio.sleep(0.05)
                self.assertEqual(slow.get('step'), 'timing')
                await state.control({'action': 'remove', 'key': slow['key']})
                release.set()
                nxt = await state.add('bbbbbbbbbbb', 'B', 'Next')
                for _ in range(60):
                    if state.current is nxt:
                        break
                    await asyncio.sleep(0.05)
                self.assertIs(state.current, nxt)
                # Undoing the removal prepares it again rather than leaving it half done.
                self.assertEqual(slow['status'], 'queued')
            finally:
                release.set()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

    async def test_meta_is_read_as_utf8_whatever_the_locale(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from ktvibes import worker
        read_text = Path.read_text
        def windows(self, encoding=None, errors=None):
            return read_text(self, encoding=encoding or 'cp1252', errors=errors)  # Windows reads text as its ANSI code page by default
        hints = []
        async def fetch(artist, title, duration, extra):
            hints.extend(extra)
            return {'raw': '', 'lines': []}
        state = State()
        with tempfile.TemporaryDirectory() as temp, \
             patch.object(Path, 'read_text', windows), \
             patch.object(worker, 'fetch_video', lambda *args: None), \
             patch.object(worker.stems, 'ready', lambda folder: True), \
             patch.object(worker.sf, 'info', lambda path: SimpleNamespace(duration=100)), \
             patch.object(worker.lyrics, 'fetch', fetch):
            folder = Path(temp) / 'aaaaaaaaaaa'
            folder.mkdir()
            worker.save_meta(folder, {'source_title': '周杰倫 Jay Chou【晴天】', 'stem_gain': 2.0})
            task = asyncio.create_task(worker.run(state, Path(temp)))
            try:
                item = await state.add('aaaaaaaaaaa', '周杰倫', '晴天')
                for _ in range(60):
                    if item['status'] == 'ready':
                        break
                    await asyncio.sleep(0.05)
                self.assertEqual(item['status'], 'ready')
                self.assertEqual(hints, ['周杰倫 Jay Chou【晴天】'])
                self.assertEqual(item['gain'], 2.0)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task


class WorkerTests(unittest.TestCase):
    def test_old_stems_migrate_to_opus_with_gain(self):
        import tempfile
        from pathlib import Path
        import numpy as np
        import soundfile as sf
        from ktvibes import stems
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            self.assertIsNone(stems.migrate(folder, None))
            # A steady tone above full scale, as Demucs stems can be; Opus is lossy, so compare levels.
            tone = 1.5 * np.sin(np.arange(48000) * 2 * np.pi * 440 / 48000).astype('float32')[:, None].repeat(2, 1)
            level = lambda x: float(np.sqrt(np.mean(x[4000:-4000] ** 2)))
            sf.write(folder / 'vocals.wav', tone / 3, 48000, subtype='FLOAT')
            sf.write(folder / 'no_vocals.wav', tone, 48000, subtype='FLOAT')
            gain = stems.migrate(folder, None)
            self.assertTrue(stems.ready(folder))
            self.assertFalse((folder / 'vocals.wav').exists())
            restored, rate = sf.read(folder / 'no_vocals.opus', dtype='float32')
            self.assertEqual(rate, 48000)
            self.assertAlmostEqual(level(restored) * gain, level(tone), delta=0.02)
            # FLAC from the previous version was stored scaled by its gain; the level survives conversion.
            for name in stems.NAMES:
                (folder / f'{name}.opus').unlink()
            sf.write(folder / 'vocals.flac', tone / 3 / 2, 44100, subtype='PCM_24')
            sf.write(folder / 'no_vocals.flac', tone / 2, 44100, subtype='PCM_24')
            gain = stems.migrate(folder, 2.0)
            self.assertFalse((folder / 'no_vocals.flac').exists())
            vocals, _ = sf.read(stems.path(folder, 'vocals'), dtype='float32')
            self.assertAlmostEqual(level(vocals) * gain, level(tone / 3), delta=0.02)

    def test_timed_lyrics_are_reused_until_the_lrc_changes(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import numpy as np
        import soundfile as sf
        from ktvibes import worker
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            sf.write(folder / 'vocals.wav', np.zeros((8000, 2), dtype='float32'), 8000)
            with patch.object(worker.align, 'align') as align:
                first = worker.timed_lyrics(folder, '[00:00.10]hello', folder / 'vocals.wav', parse_lrc('[00:00.10]hello'))
                again = worker.timed_lyrics(folder, '[00:00.10]hello', folder / 'vocals.wav', parse_lrc('[00:00.10]hello'))
                self.assertEqual(align.call_count, 1)
                self.assertEqual(first, again)
                worker.timed_lyrics(folder, '[00:00.10]goodbye', folder / 'vocals.wav', parse_lrc('[00:00.10]goodbye'))
                self.assertEqual(align.call_count, 2)
            # Without the aligner, the energy estimate is kept and only retried in a later run.
            with patch.object(worker.align, 'align', side_effect=RuntimeError) as align:
                worker.timed_lyrics(folder, '[00:00.10]again', folder / 'vocals.wav', parse_lrc('[00:00.10]again'))
                worker.timed_lyrics(folder, '[00:00.10]again', folder / 'vocals.wav', parse_lrc('[00:00.10]again'))
                self.assertEqual(align.call_count, 1)
                with patch.object(worker, 'STARTED', time.time() + 60):  # as if KTVibes restarted
                    worker.timed_lyrics(folder, '[00:00.10]again', folder / 'vocals.wav', parse_lrc('[00:00.10]again'))
                self.assertEqual(align.call_count, 2)

    def test_a_cache_that_cannot_be_saved_still_keeps_its_timing(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import numpy as np
        import soundfile as sf
        from ktvibes import worker
        raw = '[00:00.10]東京の空'
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            sf.write(folder / 'vocals.wav', np.zeros((8000, 2), dtype='float32'), 8000)
            with patch.object(worker.align, 'align') as align:
                first = worker.timed_lyrics(folder, raw, folder / 'vocals.wav', parse_lrc(raw))
                timed = json.loads((folder / 'timed.json').read_text(encoding='utf-8'))
                del timed['guides']  # an older cache, so the guides are refreshed
                (folder / 'timed.json').write_text(json.dumps(timed, ensure_ascii=False), encoding='utf-8')
                with patch.object(worker, 'save_timed', side_effect=OSError('read-only')):
                    again = worker.timed_lyrics(folder, raw, folder / 'vocals.wav', parse_lrc(raw))
            self.assertEqual(align.call_count, 1)  # not aligned again
            self.assertEqual(again, first)

    def test_songs_timed_before_kana_get_it_without_aligning_again(self):
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        import numpy as np
        import soundfile as sf
        from ktvibes import worker
        raw = '[00:00.10]東京の空'
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            sf.write(folder / 'vocals.wav', np.zeros((8000, 2), dtype='float32'), 8000)
            with patch.object(worker.align, 'align') as align:
                worker.timed_lyrics(folder, raw, folder / 'vocals.wav', parse_lrc(raw))
                timed = json.loads((folder / 'timed.json').read_text(encoding='utf-8'))
                del timed['guides']  # as an older version saved it
                for line in timed['lines']:
                    line['units'] = [unit[:6] for unit in line['units']]
                (folder / 'timed.json').write_text(json.dumps(timed, ensure_ascii=False), encoding='utf-8')
                again = worker.timed_lyrics(folder, raw, folder / 'vocals.wav', parse_lrc(raw))
                # The guides are saved back, so the next play reads them straight from the cache.
                self.assertEqual(json.loads((folder / 'timed.json').read_text(encoding='utf-8'))['guides'], worker.GUIDES_VERSION)
                self.assertEqual(align.call_count, 1)
        self.assertEqual([unit[6] for unit in again[0]['units']], ['とうきょう', '', '', 'そら'])

    def test_timed_lyrics_add_kana_for_japanese(self):
        from unittest.mock import patch
        import numpy as np
        import soundfile as sf
        from ktvibes import worker
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            sf.write(folder / 'vocals.wav', np.zeros((8000, 2), dtype='float32'), 8000)
            with patch.object(worker.align, 'align'):
                lines = worker.timed_lyrics(folder, '[00:00.10]名前を', folder / 'vocals.wav', parse_lrc('[00:00.10]名前を'))
        self.assertEqual([(u[0], u[3], u[6], u[7]) for u in lines[0]['units']], [('名', 'namae', 'なまえ', 0), ('前', '', '', 0), ('を', 'wo', '', None)])

if __name__ == '__main__':
    unittest.main()

class LyricsMatchTests(unittest.TestCase):
    def test_cantonese_gets_jyutping_and_is_detected(self):
        from ktvibes import lyrics
        lines = [{'t': 0, 'text': '我哋喺度', 'units': [[c, 0, 1] for c in '我哋喺度']}, {'t': 1, 'text': '冇嘢', 'units': [[c, 1, 2] for c in '冇嘢']}]
        self.assertTrue(lyrics.cantonese(lines))
        self.assertEqual([u[5] for u in lyrics.add_jyutping(lines)[0]['units']], ['ngo5', 'dei6', 'hai2', 'dou6'])
        self.assertFalse(lyrics.cantonese([{'t': 0, 'text': '我是你的'}]))

    def test_japanese_gets_romaji_not_pinyin(self):
        from ktvibes import lyrics
        units = lyrics.split_units('きっと世界 ちゃんと Love')
        self.assertEqual(lyrics.romaji(units), ['ki', '', 'tto', 'sekai', '', 'cha', '', 'n', 'to', ''])
        lines = [{'t': 0, 'text': '世界', 'units': [['世', 0, 1], ['界', 1, 2]]}, {'t': 2, 'text': 'ありがとう', 'units': [[c, 2, 3] for c in 'ありがとう']}]
        lines = lyrics.add_pinyin(lyrics.add_romaji(lines))
        self.assertEqual(lines[0]['units'][0][3], 'sekai')  # a kanji-only line in a Japanese song is still Japanese

    def test_japanese_gets_kana_over_each_kanji_run(self):
        from ktvibes import guides, lyrics
        texts = ['思い出が 消えても', '僕の名前を 時々 ', 'Loveの言葉', 'ありがとう']
        lines = [{'t': i, 'text': t, 'units': [[u, i, i + 1] for u in lyrics.split_units(t)]} for i, t in enumerate(texts)]
        # The worker's order: kana comes after the guides that rewrite unit[3:] onwards.
        lyrics.add_kana(lyrics.add_jyutping(guides.add_hangul(lyrics.add_korean_romanization(lyrics.add_pinyin(lyrics.add_romaji(lines))))))
        read = lambda line: [(u[0], u[6], u[7]) for u in line['units'] if u[6] or u[7] is not None]
        # Okurigana stay bare: 思い出 is おも over 思 and で over 出; 消え is き over 消.
        self.assertEqual(read(lines[0]), [('思', 'おも', 0), ('出', 'で', 2), ('消', 'き', 5)])
        # A compound is one group, its reading on the first unit; a trailing space stays with its unit.
        self.assertEqual(read(lines[1]), [('僕', 'ぼく', 0), ('名', 'なまえ', 2), ('前', '', 2), ('時', 'ときどき', 6), ('々 ', '', 6)])
        self.assertEqual(read(lines[2]), [('言', 'ことば', 5), ('葉', '', 5)])
        self.assertEqual(lines[2]['units'][0][3:], ['', '러브', '', '', None])  # the guides before it keep their slots
        self.assertEqual(read(lines[3]), [])
        # A Chinese song gets no kana slots, so the remote offers no kana guide for it.
        chinese = lyrics.add_kana([{'t': 0, 'text': '我愛你', 'units': [[c, 0, 1, 'x'] for c in '我愛你']}])
        self.assertEqual(chinese[0]['units'][0], ['我', 0, 1, 'x'])

    def test_original_script_beats_romanized_record(self):
        from ktvibes import lyrics
        romanized = {"trackName": "Spring Day", "duration": 274, "syncedLyrics": "[00:10.00] bogo sipda"}
        hangul = {"trackName": "Spring Day", "duration": 276, "syncedLyrics": "[00:10.00] 보고 싶다"}
        japanese = {"trackName": "Spring Day", "duration": 274, "syncedLyrics": "[00:10.00] 会いたい"}
        best = min([romanized, japanese, hangul], key=lambda c: lyrics.rank(c, ["Spring Day"], 274, "ko"))
        self.assertIs(best, hangul)

    def test_script_tells_korean_japanese_and_chinese_apart(self):
        from ktvibes import lyrics
        self.assertEqual([lyrics.script(t) for t in ("보고 싶다", "会いたい", "晴天", "bogo sipda")], ["ko", "ja", "zh", "latin"])
        self.assertEqual(lyrics.wanted_script("BTS (방탄소년단)", "Spring Day"), "ko")
        self.assertIsNone(lyrics.wanted_script("NewJeans", "Super Shy"))

    def test_untimed_synced_lyrics_are_rejected(self):
        from unittest.mock import patch
        from ktvibes import lyrics
        untimed = {'trackName': '一路向北', 'duration': 301.0, 'syncedLyrics': '後視鏡裏的世界\n越來越遠的道別'}
        timed = {'trackName': '一路向北', 'duration': 302.0, 'syncedLyrics': '[00:20.00]後視鏡裏的世界'}
        class Response:
            def __init__(self, status, data): self.status_code, self.data = status, data
            def json(self): return self.data
            def raise_for_status(self): pass
        class Client:
            def __init__(self, *a, **k): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *a): pass
            async def get(self, path, params):
                return Response(404, {}) if path == '/api/get' else Response(200, [untimed, timed])
        with patch('httpx.AsyncClient', Client):
            result = asyncio.run(lyrics.fetch('周杰倫', '一路向北', 301.2))
        self.assertEqual(result['lines'], [{'t': 20.0, 'text': '後視鏡裏的世界'}])

    def lrclib(self, answer):
        """Patches the LRCLIB client: answer(path, params) gives (status, json), or raises."""
        from unittest.mock import patch
        import httpx
        from ktvibes import lyrics
        def handle(request):
            status, body = answer(request.url.path, dict(request.url.params))
            return httpx.Response(status, json=body)
        return patch.object(lyrics, 'lrclib', lambda: httpx.AsyncClient(base_url='https://lrclib.net', transport=httpx.MockTransport(handle)))

    def test_one_lookup_timeout_does_not_lose_the_lyrics(self):
        from unittest.mock import AsyncMock, patch
        import httpx
        from ktvibes import lyrics
        calls = []
        def answer(path, params):
            calls.append(path)
            if len(calls) == 1:
                raise httpx.ReadTimeout('slow')
            return 200, {'id': 1, 'trackName': 'Hello', 'artistName': 'Adele', 'duration': 295, 'syncedLyrics': '[00:05.00]Hello'}
        with self.lrclib(answer), patch.object(lyrics.asyncio, 'sleep', AsyncMock()):
            self.assertEqual(asyncio.run(lyrics.fetch('Adele', 'Hello', 295))['raw'], '[00:05.00]Hello')
        self.assertEqual(calls, ['/api/get', '/api/get'])

    def test_title_search_does_not_take_another_artists_song(self):
        from ktvibes import lyrics
        theirs = {'id': 1, 'trackName': 'Hello', 'artistName': 'Lionel Richie', 'duration': 295, 'syncedLyrics': '[00:05.00]Is it me'}
        def answer(path, params):
            return (404, {}) if path == '/api/get' else (200, [theirs] if set(params) == {'track_name'} else [])
        with self.lrclib(answer):
            self.assertEqual(asyncio.run(lyrics.fetch('Adele', 'Hello', 295))['raw'], '')
            self.assertEqual(len(asyncio.run(lyrics.candidates('Adele', 'Hello', 295, exhaustive=True))), 1)  # the picker still offers it

    def test_stranger_only_when_names_can_be_compared(self):
        from ktvibes.lyrics import stranger
        for ours, theirs in [('周杰倫', 'Jay Chou'), ('周杰倫', '周杰伦'), ('아이유(IU)', 'IU'), ('P!nk', 'Pink'), ('Beyoncé', 'Beyonce'),
                             ('Queen & David Bowie', 'David Bowie'), ('TheWeekndVEVO', 'The Weeknd'), ('Adele', None)]:
            self.assertFalse(stranger({'artistName': theirs}, ours), (ours, theirs))
        self.assertFalse(stranger({'artistName': 'Simple Plan'}, 'Lyrics Channel', ('Perfect - Simple Plan',)))
        for ours, theirs in [('Adele', 'Lionel Richie'), ('The Weeknd', 'The Killers'), ('周杰倫', '林俊傑')]:
            self.assertTrue(stranger({'artistName': theirs}, ours), (ours, theirs))

    def test_rate_limited_lookup_stops_and_reports(self):
        # LRCLIB's 429 must reach the remote as a wait, not be retried on every search variant
        # or mistaken for a record that no longer exists.
        from unittest.mock import patch
        import httpx
        from ktvibes import lyrics
        calls = []
        class Client:
            def __init__(self, *a, **k): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *a): pass
            async def get(self, path, params=None):
                calls.append(path)
                if path == '/api/get' and exact:
                    return httpx.Response(200, json=exact, request=httpx.Request('GET', 'https://lrclib.net' + path))
                status = 404 if path in ('/api/get', '/api/get/9') else 429
                return httpx.Response(status, json={}, request=httpx.Request('GET', 'https://lrclib.net' + path))
        exact = None
        with patch('httpx.AsyncClient', Client):
            with self.assertRaises(httpx.HTTPStatusError):
                asyncio.run(lyrics.candidates('아이유(IU)', '좋은 날', 233, exhaustive=True))
            self.assertEqual(calls, ['/api/get', '/api/search'])
            # A romanized record found before the limit is sung for now, but marked partial so the song is retried later.
            exact = {'id': 1, 'trackName': '좋은 날', 'duration': 233, 'syncedLyrics': '[00:10.00]joeun nal'}
            result = asyncio.run(lyrics.fetch('아이유(IU)', '좋은 날', 233))
            self.assertTrue(result['partial'])
            self.assertEqual(result['raw'], exact['syncedLyrics'])
            # The remote's picker still reports the wait rather than a list missing versions.
            with self.assertRaises(httpx.HTTPStatusError):
                asyncio.run(lyrics.candidates('아이유(IU)', '좋은 날', 233, exhaustive=True))
            self.assertIsNone(asyncio.run(lyrics.record(9)))
            with self.assertRaises(httpx.HTTPStatusError) as limited:
                asyncio.run(lyrics.record(7))
        self.assertEqual(limited.exception.response.status_code, 429)

    def test_variants_split_bilingual_names(self):
        from ktvibes.lyrics import variants
        self.assertEqual(variants("아이유(IU)"), ["아이유(IU)", "아이유", "IU"])
        self.assertEqual(variants("晴天"), ["晴天"])
        self.assertEqual(variants("周杰倫 Jay Chou"), ["周杰倫 Jay Chou", "周杰倫", "Jay Chou"])
        self.assertEqual(variants("安靜 Silence"), ["安靜 Silence", "安靜", "Silence"])

    def test_rank_prefers_title_match_over_duration(self):
        from ktvibes.lyrics import rank
        a = {"trackName": "Good day (좋은 날)", "duration": 236.0}
        b = {"trackName": "Rain Drop", "duration": 235.6}
        self.assertLess(rank(a, ["좋은 날"], 235.6), rank(b, ["좋은 날"], 235.6))

    def test_units_follow_synthetic_vocal_energy(self):
        from ktvibes.lyrics import time_units
        # Synthetic envelope, 0.05s frames: singing 1-2s, silence 2-3s, singing 3-4s.
        energy = [0.0] * 20 + [1.0] * 20 + [0.0] * 20 + [1.0] * 20 + [0.0] * 40
        lines = time_units([{'t': 1.0, 'text': '你好'}, {'t': 5.0, 'text': ''}], energy)
        (a, a_start, a_end), (b, b_start, b_end) = lines[0]['units']
        self.assertEqual((a, b), ('你', '好'))
        self.assertAlmostEqual(a_start, 1.0)
        self.assertLessEqual(a_end, 2.1)
        self.assertGreaterEqual(b_start, 2.9)
        self.assertLessEqual(b_end, 4.1)

    def test_whole_song_shift_found_from_vocal_onsets(self):
        import numpy as np
        from ktvibes.lyrics import find_shift, shift_lines
        stamps = [4.0, 11.5, 17.0, 26.5, 33.0, 41.5, 47.0, 55.5, 61.0, 68.5, 74.0, 82.5]
        lines = [{'t': t, 'text': 'la la'} for t in stamps]
        def sung(offset):
            energy = np.zeros(1900)  # 95 s of 50 ms frames
            for t in stamps:
                start = int((t + offset) / .05)
                energy[start:start + 40] = 1  # two seconds of singing per line
            return energy
        self.assertAlmostEqual(find_shift(lines, sung(3.3)), 3.3, delta=.1)
        self.assertEqual(find_shift(lines, sung(0)), 0)
        self.assertEqual(find_shift(lines, sung(.3)), 0)  # small offsets are left to per-line alignment
        self.assertEqual(find_shift(lines, np.random.default_rng(1).random(1900)), 0)  # no clear fit
        lines[0]['units'] = [['la ', 4.0, 4.5]]
        shift_lines(lines, 3.3)
        self.assertEqual((lines[0]['t'], lines[0]['units'][0][1:]), (7.3, [7.3, 7.8]))

    def test_sections_after_a_cut_break_move_again(self):
        import numpy as np
        from ktvibes.lyrics import find_shift, shift_lines, shift_sections
        # Fix You: its singing (start frame, length) and LRC stamps. The vocals start ~2 s before the stamps,
        # but with lines ~7 s apart, shifting every stamp back a whole line also lands on singing, and scored higher.
        runs = [(227, 6), (234, 21), (257, 8), (276, 11), (289, 35), (368, 7), (377, 5), (385, 4), (390, 20), (415, 5),
                (422, 4), (428, 41), (508, 9), (519, 17), (538, 13), (556, 4), (562, 47), (632, 10), (644, 84), (791, 4),
                (797, 14), (812, 41), (856, 42), (931, 30), (963, 16), (980, 11), (998, 29), (1071, 18), (1090, 29),
                (1122, 12), (1135, 39), (1199, 15), (1217, 101), (1401, 33), (1437, 50), (1489, 31), (1544, 32),
                (1577, 51), (1629, 8), (1640, 31), (1678, 4), (1683, 31), (1715, 49), (1776, 17), (1921, 19), (1948, 12),
                (1961, 4), (1966, 51), (2061, 7), (2069, 89), (2198, 6), (2205, 99), (2324, 15), (2340, 100), (2527, 15),
                (2543, 4), (2548, 14), (2564, 50), (2615, 34), (2669, 85), (2756, 7), (2766, 32), (2810, 86), (2904, 24),
                (4041, 33), (4099, 52), (4162, 38), (4201, 74), (4276, 5), (4315, 33), (4372, 144), (4588, 36),
                (4646, 23), (4671, 32), (4706, 114), (4863, 36), (4900, 11), (4919, 146), (5137, 34), (5172, 84),
                (5274, 121), (5406, 5), (5412, 375), (5854, 15)]
        energy = np.zeros(5876)
        for start, length in runs:
            energy[start:start + length] = 1
        stamps = [13.18, 20.29, 27.41, 33.32, 41.3, 48.53, 55.25, 61.66, 71.92, 79.02, 85.95, 105.02, 111.66, 118.55,
                  124.89, 135.35, 142.18, 149.3, 210.85, 217.04, 224.64, 238.28, 244.04, 251.98, 265.69, 272.31, 279.18]
        lines = [{'t': t, 'text': 'la'} for t in stamps]
        self.assertAlmostEqual(find_shift(lines, energy), -2, delta=.3)
        # The video also cuts ~7 s from the break after the first chorus, so later sections move again.
        gaps = [{'t': t, 'text': ''} for t in (39.56, 68.44, 92.14, 131.48, 155.64, 262.73, 285.32)]
        song = sorted(lines + gaps, key=lambda line: line['t'])
        shift_lines(song, -1.95)
        moved = shift_sections(song, energy)
        self.assertEqual(moved[:3], [0, 0, 0])  # sections already in place stay
        for later in moved[3:]:
            self.assertAlmostEqual(later, -7, delta=.5)

    def test_sections_stay_when_the_song_opens_on_its_first_word(self):
        import numpy as np
        from ktvibes.lyrics import shift_sections
        # Love The Way You Lie (Part II): sung from 0.23 s, with no quiet half second before it to compare.
        # That scored the opening as misplaced, moved it ~6 s, and the move carried into every later section.
        stamps = [0.23, 5.86, 11.56, 17.1, 23.22, 29.38, 35.28, 40.5]
        energy = np.zeros(1000)
        for t in stamps:
            energy[round(t / .05):round(t / .05) + 50] = 1
        song = sorted([{'t': t, 'text': 'la'} for t in stamps] + [{'t': t, 'text': ''} for t in (8.71, 14.0, 20.0, 26.0)],
                      key=lambda line: line['t'])
        self.assertEqual(set(shift_sections(song, energy)), {0})

    def test_a_long_video_intro_is_found(self):
        import numpy as np
        from ktvibes.lyrics import find_shift
        # Adele's Hello: the music video talks for ~75 s before the song, past the usual 30 s search.
        stamps = [5.82, 11.47, 17.81, 23.23, 30.1, 35.9, 41.2, 47.6, 53.3, 58.8, 64.5, 70.2]
        energy = np.zeros(3000)
        for t in stamps:
            energy[round((t + 75) / .05):round((t + 75) / .05) + 40] = 1
        self.assertAlmostEqual(find_shift([{'t': t, 'text': 'la'} for t in stamps], energy), 75, delta=.1)

    def test_a_silent_intro_is_found_when_the_song_has_no_pauses(self):
        import numpy as np
        from ktvibes.lyrics import find_shift
        # BIGBANG's Lies: the video adds ~23 s, a few words are spoken over it, then it is sung without a break.
        stamps = [17.2, 19.37, 21.85, 25.54, 28.31, 32.25, 34.7, 36.28, 40.06, 43.58, 45.54, 47.98, 50.12, 55.35]
        lines = [{'t': t, 'text': 'la'} for t in stamps]
        energy = np.zeros(2400)
        energy[636:646] = .3
        energy[811:] = 1
        self.assertAlmostEqual(find_shift(lines, energy), 23.35, delta=.1)
        # A softly sung opening is quiet, not silent, and stays where it is.
        soft = energy.copy()
        soft[344:811] = .1
        self.assertEqual(find_shift(lines, soft), 0)
        # So does a song whose later lines would be pushed past the end.
        self.assertEqual(find_shift(lines, energy[:1500]), 0)

    def test_a_song_that_fits_is_not_moved_to_a_far_repeat(self):
        import numpy as np
        from ktvibes.lyrics import find_shift
        # Stamps that fit as they are, if only a third of them clearly (soft singing), in audio where the
        # pattern repeats in full 60 s later: three times as good a fit, but the far search for long intros
        # only runs when the stamps fit badly as they are.
        stamps = [5.82, 11.47, 17.81, 23.23, 30.1, 35.9, 41.2, 47.6, 53.3, 58.8, 64.5, 70.2]
        energy = np.zeros(4000)
        for index, t in enumerate(stamps):
            for at in ((t, t + 60) if index % 3 == 0 else (t + 60,)):
                energy[round(at / .05):round(at / .05) + 40] = 1
        self.assertEqual(find_shift([{'t': t, 'text': 'la'} for t in stamps], energy), 0)

    def test_an_onset_of_minus_one_is_still_inside_the_audio(self):
        import numpy as np
        from ktvibes.lyrics import line_scores
        energy = np.zeros(400)
        energy[:20] = 1  # sung for the first second, then silent: a line at 1 s scores -1
        scores = line_scores([{'t': 1.0}, {'t': 30.0}], energy, .05, 0)
        self.assertEqual(scores[0, 0], -1.0)
        self.assertTrue(np.isnan(scores[1, 0]))  # past the end of the audio

    def test_a_short_section_after_a_cut_moves_with_the_rest(self):
        import numpy as np
        from ktvibes.lyrics import shift_sections
        # The video cuts 4 s from the break before a two-line bridge. Two lines alone are too little to move
        # a section, but the lines after the bridge are off by the same 4 s, so all of them move together.
        sung = [[5, 9.5, 15], [30, 34.5], [45, 49, 54.5, 58], [70, 75.5, 79]]
        gaps = [18, 37, 61, 82]
        energy = np.zeros(2000)
        for t in (t for section in sung for t in section):
            energy[round(t / .05):round(t / .05) + 30] = 1
        song = []
        for index, (section, gap) in enumerate(zip(sung, gaps)):
            late = 4 if index else 0
            song += [{'t': t + late, 'text': 'la'} for t in section] + [{'t': gap + late, 'text': ''}]
        self.assertEqual(shift_sections(song, energy), [0, -4, -4, -4])

    def test_line_switches_after_last_word_and_before_first(self):
        from ktvibes.lyrics import line_starts
        lines = [{'t': 27.08, 'text': 'Go ahead and bark after dark', 'units': [['Go ', 26.8, 26.9], ['dark', 29.23, 29.33]]},
                 {'t': 29.03, 'text': 'Fallen star', 'units': [['Fallen ', 30.04, 30.58], ['star', 30.68, 31.16]]},
                 {'t': 31.0, 'text': 'overlap', 'units': [['overlap', 31.1, 31.5]]},
                 {'t': 40.0, 'text': ''}]
        line_starts(lines)
        # Sanctuary: the stamp for "Fallen star" (29.03) cut off "after dark", sung until 29.33.
        self.assertEqual([line['start'] for line in lines], [26.5, 29.74, 31.1, 40.0])

    def test_backing_vocal_lines_overlap_the_lead(self):
        from ktvibes.lyrics import line_end, line_starts
        # Numb: "(Caught in the undertow…)" is stamped while the lead line is still being sung.
        lines = [{'t': 34.09, 'text': 'Put under the pressure of walking in your shoes', 'units': [['Put ', 34.1, 34.4], ['shoes', 40.2, 40.9]]},
                 {'t': 39.3, 'text': '(Caught in the undertow, just caught in the undertow)', 'units': [['(Caught ', 39.4, 39.8], ['undertow)', 42.0, 42.6]]},
                 {'t': 42.54, 'text': 'Every step that I take', 'units': [['Every ', 42.6, 42.9], ['take', 44.0, 44.5]]}]
        self.assertEqual(line_end(lines, 0), 42.54)  # aligned up to the next lead line, not cut at the echo
        self.assertEqual(line_end(lines, 1), 42.54)
        line_starts(lines)
        self.assertEqual([line['start'] for line in lines], [33.8, 39.1, 42.3])
        self.assertEqual([line.get('over') for line in lines], [None, 0, None])

    def test_lines_align_in_runs_split_at_gaps_and_backing_vocals(self):
        from ktvibes.align import runs
        lines = [{'t': 0, 'text': 'a'}, {'t': 3, 'text': 'b'}, {'t': 5, 'text': '(echo)'}, {'t': 6, 'text': 'c'},
                 {'t': 9, 'text': ''}, {'t': 20, 'text': 'd'}, {'t': 30, 'text': 'e'}, {'t': 70, 'text': 'f'}]
        words = {i: ['x'] for i, line in enumerate(lines) if line['text']}
        self.assertEqual(runs(lines, words), [[0, 1], [2], [3], [5, 6], [7]])

    def test_energy_timing_starts_after_the_previous_line(self):
        from ktvibes.lyrics import time_units
        lines = [{'t': 0, 'text': 'one', 'units': [['one', 0.5, 4.2]]}, {'t': 3.5, 'text': 'two'}, {'t': 9, 'text': ''}]
        time_units(lines, [1.0] * 200)
        self.assertGreaterEqual(lines[1]['units'][0][1], 4.2)  # the stamp (3.5) is before "one" is finished

    def test_enhanced_lrc_word_stamps(self):
        line = parse_lrc('[00:01.00]<00:01.00>Hel<00:01.50>lo')[0]
        self.assertEqual(line['text'], 'Hello')
        self.assertEqual(line['units'], [['Hel', 1.0, 1.5], ['lo', 1.5, 2.5]])

    def test_pinyin_per_unit_uses_line_context(self):
        from ktvibes.lyrics import add_pinyin
        lines = add_pinyin([{'t': 0, 'text': '还是 ok', 'units': [['还', 0, 1], ['是 ', 1, 2], ['ok', 2, 3]]},
                            {'t': 3, 'text': '좋은', 'units': [['좋', 3, 4], ['은', 4, 5]]}])
        self.assertEqual([u[3] for u in lines[0]['units']], ['hái', 'shì', ''])
        self.assertEqual(len(lines[1]['units'][0]), 3)

    def test_korean_romanization_follows_pronunciation(self):
        from ktvibes.lyrics import add_korean_romanization, romanize
        self.assertEqual(romanize('실라면'), ['sil', 'la', 'myeon'])
        units = [['눈', 0, 1], ['물', 1, 2], ['이 ', 2, 3], ['좋', 3, 4], ['은', 4, 5]]
        add_korean_romanization([{'t': 0, 'text': '눈물이 좋은', 'units': units}])
        self.assertEqual([u[3] for u in units], ['nun', 'mu', 'ri', 'jo', 'eun'])

    def test_korean_g2p_loads_only_for_korean_lyrics(self):
        import sys
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from ktvibes import lyrics
        G2p = Mock(return_value=lambda text: text)
        lyrics.g2p.cache_clear()
        self.addCleanup(lyrics.g2p.cache_clear)  # don't leave the fake behind for other tests
        with patch.dict(sys.modules, {'g2pk2': SimpleNamespace(G2p=G2p)}):
            lyrics.add_korean_romanization([{'t': 0, 'text': '愛してる', 'units': [['愛', 0, 1]]}, {'t': 1, 'text': 'I love you', 'units': [['I ', 1, 2]]}])
            G2p.assert_not_called()  # loading it takes seconds
            # Hangul with a reading already (romaji in a Japanese song) needs none either.
            lyrics.add_korean_romanization([{'t': 0, 'text': '사랑', 'units': [['사', 0, 1, 'sa'], ['랑', 1, 2, 'rang']]}])
            G2p.assert_not_called()
            units = [['사', 0, 1], ['랑', 1, 2]]
            lyrics.add_korean_romanization([{'t': 0, 'text': '사랑', 'units': units}])
            G2p.assert_called_once()
            self.assertEqual([u[3] for u in units], ['sa', 'rang'])

    def test_aligner_letters_cover_all_scripts(self):
        from ktvibes.align import spoken_letters
        self.assertEqual(spoken_letters(['我', '好 ', '좋', '은 ', "Don't ", 'café', ', ']),
                         ['wo', 'hao', 'jot', 'eun', "don't", 'cafe', ''])

    def test_enhanced_lrc_voice_tag_and_end_stamp(self):
        line = parse_lrc('[00:06.00]v2: <00:06.00>a<00:06.40>pateu <00:07.00>')[0]
        self.assertEqual((line['text'], line['voice']), ('apateu', 'v2'))
        self.assertEqual(line['units'], [['a', 6.0, 6.4], ['pateu ', 6.4, 7.0]])

class GuideTests(unittest.TestCase):
    def test_english_to_hangul(self):
        from ktvibes.guides import english_hangul
        self.assertEqual([english_hangul(w) for w in ['someone', 'kiss', 'lips', 'crazy', 'queen', 'sweet', "Don't,", 'tryna']],
                         ['섬원', '키스', '립스', '크레이지', '퀸', '스위트', '돈트', ''])

    def test_chinese_to_hangul_standard_table(self):
        from ktvibes.guides import pinyin_hangul
        self.assertEqual([pinyin_hangul(s) for s in ['qing', 'tian', 'zhou', 'jie', 'lun', 'zhi', 'si', 'yi', 'xue', 'lv']],
                         ['칭', '톈', '저우', '제', '룬', '즈', '쓰', '이', '쉐', '뤼'])

    def test_add_hangul_keeps_latin_slot(self):
        from ktvibes.guides import add_hangul
        units = [['晴', 0, 1, 'qíng'], ['天 ', 1, 2, 'tiān'], ['kiss', 2, 3]]
        add_hangul([{'t': 0, 'text': '晴天 kiss', 'units': units}])
        self.assertEqual([u[3:] for u in units], [['qíng', '칭'], ['tiān', '톈'], ['', '키스']])


class SongbookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cache = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def song(self, video_id, mtime, **meta):
        folder = self.cache / video_id
        folder.mkdir()
        path = folder / 'meta.json'
        path.write_text(json.dumps({'artist': 'IU', 'title': video_id, **meta}), encoding='utf-8')
        os.utime(path, (mtime, mtime))
        return path

    def test_numbers_start_at_10001_and_never_repeat(self):
        from ktvibes import songbook
        meta = {}
        self.assertEqual(songbook.assign(self.cache, meta), 10001)
        self.song('aaaaaaaaaaa', 1, number=10001)
        self.song('bbbbbbbbbbb', 2, number=10007)
        meta = {}
        self.assertEqual(songbook.assign(self.cache, meta), 10008)
        kept = {'number': 10003}
        self.assertEqual(songbook.assign(self.cache, kept), 10003)  # a number is for life
        self.assertEqual(songbook.numbers(self.cache), {10001: 'aaaaaaaaaaa', 10007: 'bbbbbbbbbbb'})
        self.assertEqual(songbook.find(self.cache, 10007)[0], 'bbbbbbbbbbb')
        self.assertIsNone(songbook.find(self.cache, 10002))

    def test_backfill_numbers_prepared_songs_oldest_first_and_keeps_timestamps(self):
        from ktvibes import songbook
        newer = self.song('bbbbbbbbbbb', 200)
        older = self.song('aaaaaaaaaaa', 100)
        self.song('ccccccccccc', 300)  # not prepared: no stems
        self.song('ddddddddddd', 50, number=10001)
        songbook.backfill(self.cache, lambda folder: folder.name != 'ccccccccccc')
        self.assertEqual(json.loads(older.read_text(encoding='utf-8'))['number'], 10002)
        self.assertEqual(json.loads(newer.read_text(encoding='utf-8'))['number'], 10003)
        self.assertNotIn('number', json.loads((self.cache / 'ccccccccccc' / 'meta.json').read_text(encoding='utf-8')))
        self.assertEqual(older.stat().st_mtime, 100)  # "prepared" times feed the Recent list

class MusicEndTest(unittest.TestCase):
    def stem(self, folder, seconds_of_tone, seconds_of_silence, name="no_vocals"):
        import numpy as np, soundfile as sf
        rate = 48000
        t = np.arange(int(rate * seconds_of_tone)) / rate
        tone = 0.3 * np.sin(2 * np.pi * 440 * t)
        data = np.concatenate([tone, np.zeros(int(rate * seconds_of_silence))])
        path = Path(folder) / f"{name}.opus"
        sf.write(path, np.stack([data, data], axis=1), rate, format="OGG", subtype="OPUS")
        return path

    def test_music_end_is_where_the_trailing_silence_starts(self):
        from ktvibes import stems
        with tempfile.TemporaryDirectory() as folder:
            end = stems.music_end(self.stem(folder, 5, 4))
        self.assertAlmostEqual(end, 5, delta=0.3)

    def test_music_end_is_the_length_when_the_track_plays_to_the_end(self):
        from ktvibes import stems
        with tempfile.TemporaryDirectory() as folder:
            end = stems.music_end(self.stem(folder, 6, 0))
        self.assertAlmostEqual(end, 6, delta=0.3)

    def test_song_end_waits_for_a_last_line_sung_after_the_music_stops(self):
        from ktvibes import stems
        with tempfile.TemporaryDirectory() as folder:
            self.stem(folder, 5, 4)
            self.stem(folder, 7, 2, name="vocals")
            end = stems.song_end(Path(folder))
        self.assertAlmostEqual(end, 7, delta=0.3)

    def test_song_end_is_none_when_a_stem_cannot_be_read(self):
        from ktvibes import stems
        with tempfile.TemporaryDirectory() as folder:
            self.stem(folder, 5, 4)
            (Path(folder) / "vocals.opus").write_bytes(b"not audio")
            self.assertIsNone(stems.song_end(Path(folder)))


class WhisperAlignTests(unittest.TestCase):
    def test_should_use_auto_matrix(self):
        from types import SimpleNamespace
        from ktvibes import whisper_align

        def fake_torch(cuda_ok=True, mem=8 * 1024**3):
            return SimpleNamespace(
                cuda=SimpleNamespace(
                    is_available=lambda: cuda_ok,
                    get_device_properties=lambda _idx: SimpleNamespace(total_memory=mem),
                )
            )

        with patch.object(whisper_align, "is_available", return_value=True):
            with patch.dict("sys.modules", {"torch": fake_torch(True, 8 * 1024**3)}):
                self.assertTrue(whisper_align.should_use_auto("cuda:0"))
                self.assertFalse(whisper_align.should_use_auto("cpu"))
                self.assertFalse(whisper_align.should_use_auto("mps"))
                self.assertFalse(whisper_align.should_use_auto("xpu"))
            with patch.dict("sys.modules", {"torch": fake_torch(True, 3 * 1024**3)}):
                self.assertFalse(whisper_align.should_use_auto("cuda:0"))
            with patch.dict("sys.modules", {"torch": fake_torch(False, 8 * 1024**3)}):
                self.assertFalse(whisper_align.should_use_auto("cuda:0"))
        with patch.object(whisper_align, "is_available", return_value=False):
            with patch.dict("sys.modules", {"torch": fake_torch(True, 8 * 1024**3)}):
                self.assertFalse(whisper_align.should_use_auto("cuda:0"))

    def test_align_backend_env_overrides(self):
        from ktvibes import align, whisper_align
        with patch.object(whisper_align, "is_available", return_value=True), \
             patch.object(whisper_align, "should_use_auto", return_value=False):
            with patch.dict("os.environ", {"KTVIBES_ALIGNER": "mms"}, clear=False):
                self.assertEqual(align.backend(), "mms")
            with patch.dict("os.environ", {"KTVIBES_ALIGNER": "whisper"}, clear=False):
                self.assertEqual(align.backend(), "whisper")
            with patch.dict("os.environ", {"KTVIBES_ALIGNER": "auto"}, clear=False):
                self.assertEqual(align.backend(), "mms")
        with patch.object(whisper_align, "is_available", return_value=False):
            with patch.dict("os.environ", {"KTVIBES_ALIGNER": "whisper"}, clear=False):
                self.assertEqual(align.backend(), "mms")
        with patch.object(whisper_align, "should_use_auto", return_value=True):
            with patch.dict("os.environ", {"KTVIBES_ALIGNER": "auto"}, clear=False):
                self.assertEqual(align.backend(), "whisper")

    def test_model_cache_dir_priority(self):
        from ktvibes import whisper_align
        with patch.dict("os.environ", {"KTVIBES_WHISPER_CACHE": "X:/custom", "TORCH_HOME": "Y:/torch"}, clear=False):
            self.assertEqual(whisper_align.model_cache_dir(), "X:/custom")
        with patch.dict("os.environ", {"KTVIBES_WHISPER_CACHE": "", "TORCH_HOME": "Y:/torch"}, clear=False):
            self.assertEqual(whisper_align.model_cache_dir(), str(Path("Y:/torch") / "whisper"))
        with patch.dict("os.environ", {"KTVIBES_WHISPER_CACHE": "", "TORCH_HOME": ""}, clear=False):
            self.assertEqual(whisper_align.model_cache_dir(), str(Path.home() / ".cache" / "whisper"))

    def test_map_words_to_units_english_korean_mixed_cjk(self):
        from ktvibes import whisper_align
        # English
        en = whisper_align.map_words_to_units(
            "Baby, where is my husband",
            [("Baby,", 3.45, 3.75, 0.9), (" where", 3.85, 4.55, 0.95), (" is", 4.55, 4.75, 0.95), (" my", 4.75, 4.95, 0.99), (" husband", 4.95, 5.45, 0.99)],
        )
        self.assertEqual("".join(u[0] for u in en), "Baby, where is my husband")
        self.assertAlmostEqual(en[0][1], 3.40)
        self.assertAlmostEqual(en[-1][2], 5.40)

        # Korean multi-syllable word splits proportionally across characters.
        ko = whisper_align.map_words_to_units("거짓말이야 몰랐어", [("거짓말이야", 10.05, 11.05, 0.8), (" 몰랐어", 11.05, 11.95, 0.9)])
        self.assertEqual("".join(u[0] for u in ko), "거짓말이야 몰랐어")
        self.assertEqual(len(ko), 8)
        self.assertAlmostEqual(ko[0][1], 10.00)
        self.assertAlmostEqual(ko[4][2], 11.00)
        self.assertAlmostEqual(ko[7][2], 11.90)
        for prev, curr in zip(ko, ko[1:]):
            self.assertLessEqual(prev[1], prev[2])
            self.assertLessEqual(prev[2], curr[1])

        # Mixed Korean + English + punctuation
        mix = whisper_align.map_words_to_units(
            "I'm so sorry (거짓말)",
            [("I'm", 1.05, 1.25, 0.9), (" so", 1.25, 1.45, 0.9), (" sorry", 1.45, 1.95, 0.9), (" (거짓말)", 2.05, 2.65, 0.8)],
        )
        self.assertEqual("".join(u[0] for u in mix), "I'm so sorry (거짓말)")
        for prev, curr in zip(mix, mix[1:]):
            self.assertLessEqual(prev[1], prev[2])
            self.assertLessEqual(prev[2], curr[1])

        # CJK
        zh = whisper_align.map_words_to_units("你好世界", [("你好世界", 5.05, 5.85, 0.9)])
        self.assertEqual("".join(u[0] for u in zh), "你好世界")
        self.assertEqual(len(zh), 4)
        self.assertAlmostEqual(zh[0][1], 5.00)
        self.assertAlmostEqual(zh[-1][2], 5.80)

    def test_clean_words_and_validate_segment(self):
        from ktvibes import whisper_align
        # Leading low-prob outlier separated by >2s snaps near next word.
        cleaned = whisper_align._clean_words([("It", 7.02, 7.02, 0.0), (" starts", 18.70, 19.34, 0.95), (" with", 19.34, 19.96, 0.99)])
        self.assertAlmostEqual(cleaned[0][1], 18.50)
        self.assertAlmostEqual(cleaned[0][2], 18.70)
        self.assertTrue(whisper_align._validate_segment(cleaned, 2.0))

        # Trailing low-prob outlier snaps near previous word.
        cleaned_tail = whisper_align._clean_words([("hi", 1.0, 1.5, 0.9), (" there", 1.5, 2.0, 0.9), (" end", 9.0, 9.0, 0.01)])
        self.assertAlmostEqual(cleaned_tail[-1][1], 2.0)
        self.assertAlmostEqual(cleaned_tail[-1][2], 2.2)

        # Reject collapsed, low-prob, stretched, and gapped segments.
        self.assertFalse(whisper_align._validate_segment([], 2.0))
        self.assertFalse(whisper_align._validate_segment([("a", 5.0, 5.0, 0.9)], 2.0))
        self.assertFalse(whisper_align._validate_segment([("a", 1.0, 2.0, 0.05)], 2.0))
        self.assertFalse(whisper_align._validate_segment([("a", 1.0, 15.0, 0.9)], 2.0))
        self.assertFalse(whisper_align._validate_segment([("a", 1.0, 2.0, 0.9), ("b", 7.0, 8.0, 0.9)], 10.0))

    def test_trim_leading_silence(self):
        import numpy as np
        from ktvibes import whisper_align
        rate = 16000
        # 18 s silence + 5 s vocal -> trims to ~16.5 s (1.5 s margin)
        long_intro = np.concatenate([np.zeros(18 * rate, dtype=np.float32), np.ones(5 * rate, dtype=np.float32) * 0.5])
        trimmed, offset = whisper_align._trim_leading_silence(long_intro, rate)
        self.assertAlmostEqual(offset, 16.5, delta=0.1)
        self.assertAlmostEqual(len(trimmed) / rate, 6.5, delta=0.1)

        # Singing right at start -> no trim
        immediate = np.ones(5 * rate, dtype=np.float32) * 0.5
        trimmed2, offset2 = whisper_align._trim_leading_silence(immediate, rate)
        self.assertEqual(offset2, 0.0)
        self.assertEqual(len(trimmed2), len(immediate))

    def test_trim_leading_silence_skips_spoken_mv_intro_only(self):
        import numpy as np
        from ktvibes import whisper_align
        rate = 16000
        # BIGBANG pattern: 3 s spoken intro at 31 s, silence 34..40.5 s, singing at 40.5 s.
        audio = np.zeros(50 * rate, dtype=np.float32)
        audio[31 * rate:34 * rate] = 0.5
        audio[int(40.5 * rate):50 * rate] = 0.5
        _, offset = whisper_align._trim_leading_silence(audio, rate, first_lrc_t=40.5)
        self.assertAlmostEqual(offset, 39.0, delta=0.1)

        # RAYE pattern: continuous singing from 3.4 s with slightly late LRC at 5.3 s -> must NOT trim.
        raye = np.zeros(20 * rate, dtype=np.float32)
        raye[int(3.4 * rate):20 * rate] = 0.5
        _, offset_raye = whisper_align._trim_leading_silence(raye, rate, first_lrc_t=5.3)
        self.assertEqual(offset_raye, 0.0)

    def test_align_falls_back_to_mms_when_whisper_fails(self):
        from ktvibes import align
        lines = [{"t": 1.0, "text": "hello world"}]
        with patch.object(align, "backend", return_value="whisper"), \
             patch.object(align.whisper_align, "align", side_effect=RuntimeError("boom")), \
             patch.object(align, "_align_mms", return_value={0}) as mms_mock:
            out = align.align(lines, [0.0] * 100, 16000)
        self.assertEqual(out, {0})
        mms_mock.assert_called_once()

    def test_redistribute_collapsed_words(self):
        from ktvibes import whisper_align
        # BIGBANG [7] pattern: "수" holds 1.78 s while "없다고" collapses to 0.00 s.
        bb = whisper_align._clean_words([("어쩔", 62.40, 62.82, 1.0), (" 수", 62.82, 64.60, 0.9), (" 없다고", 64.60, 64.60, 0.5)])
        self.assertAlmostEqual(bb[1][1], 62.82)
        self.assertAlmostEqual(bb[2][2], 64.60)
        self.assertGreater(bb[1][2] - bb[1][1], 0.3)
        self.assertGreater(bb[2][2] - bb[2][1], 1.0)
        for a, b in zip(bb, bb[1:]):
            self.assertLessEqual(a[2], b[1] + 1e-9)

        # In The End [31] pattern: "Things" collapses to 0.00 s before "aren't" (0.66 s).
        lp = whisper_align._clean_words([("Things", 93.50, 93.50, 0.83), (" aren't", 93.50, 94.16, 0.97), (" the", 94.16, 94.28, 0.97)])
        self.assertAlmostEqual(lp[0][1], 93.50)
        self.assertAlmostEqual(lp[1][2], 94.16)
        self.assertGreater(lp[0][2] - lp[0][1], 0.15)
        self.assertGreater(lp[1][2] - lp[1][1], 0.3)
        for a, b in zip(lp, lp[1:]):
            self.assertLessEqual(a[2], b[1] + 1e-9)

        # BIGBANG [20] pattern: "(I" holds 1.98 s, "love" and "you" collapse to 0.00 s, "more" holds 2.00 s.
        br = whisper_align._clean_words([("(I", 108.14, 110.12, 0.01), (" love", 110.12, 110.12, 0.65), (" you", 110.12, 110.12, 0.99), (" more", 110.12, 112.12, 0.13)])
        self.assertAlmostEqual(br[0][1], 108.14)
        self.assertAlmostEqual(br[-1][2], 112.12)
        for w in br:
            self.assertGreater(w[2] - w[1], 0.2)
        for a, b in zip(br, br[1:]):
            self.assertLessEqual(a[2], b[1] + 1e-9)

    def test_split_echoes_splits_trailing_multiword_and_hangul_brackets_only(self):
        from ktvibes import lyrics
        lines = [
            {"t": 10.0, "text": "But I love you (I love you more more)"},
            {"t": 12.0, "text": "빌어 제발 잊게 해달라고 (거짓말이야)"},
            {"t": 15.0, "text": "Yeah, love is pain (dedicated)"},
            {"t": 17.0, "text": "I'm so sorry (sorry)"},
            {"t": 19.0, "text": "Diamond (yes), diamond (yes), ohhh"},
            {"t": 21.0, "text": "(Oooh yeah)"},
            {"t": 23.0, "text": "Exact line (do not split)", "exact": True},
        ]
        out = lyrics.split_echoes(lines)
        self.assertEqual(
            [l["text"] for l in out],
            [
                "But I love you",
                "(I love you more more)",
                "빌어 제발 잊게 해달라고",
                "(거짓말이야)",
                "Yeah, love is pain (dedicated)",
                "I'm so sorry (sorry)",
                "Diamond (yes), diamond (yes), ohhh",
                "(Oooh yeah)",
                "Exact line (do not split)",
            ],
        )
        self.assertTrue(lyrics.echo(out[1]))
        self.assertTrue(lyrics.echo(out[3]))
        self.assertGreater(out[1]["t"], 10.0)
        self.assertLess(out[1]["t"], 12.0)
        self.assertGreater(out[3]["t"], 12.0)
        self.assertLess(out[3]["t"], 15.0)
        # line_starts() attaches split echoes to their lead lines via `over`.
        lyrics.line_starts(out)
        self.assertEqual(out[1].get("over"), 0)
        self.assertEqual(out[3].get("over"), 2)

    def test_echo_time_units_is_not_crushed_before_next_lead_line(self):
        import numpy as np
        from ktvibes import lyrics
        lines = [
            {"t": 106.14, "text": "But I love you", "units": [["But ", 107.25, 107.43], ["I ", 107.43, 107.63], ["love ", 107.63, 107.91], ["you", 107.91, 108.13]]},
            {"t": 107.67, "text": "(I love you more more)"},
            {"t": 107.99, "text": "I'm so sorry but I love you", "units": [["I'm ", 108.17, 108.23], ["so ", 108.23, 109.39], ["you", 110.83, 110.97]]},
        ]
        energy = np.ones(int(120 / 0.05), dtype=np.float32)
        lyrics.time_units(lines, energy)
        units = lines[1]["units"]
        self.assertGreaterEqual(units[0][1], 107.83)
        self.assertLessEqual(units[0][1], 108.13)
        self.assertGreaterEqual(units[-1][2] - units[0][1], 1.5)

    def test_clean_words_snaps_edge_outlier_and_align_rejects_backward_jump(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import numpy as np
        from ktvibes import whisper_align

        snapped = whisper_align._clean_words([
            ("I ", 120.2, 120.4, 0.08),
            ("only ", 122.7, 123.1, 0.9),
            ("wanted", 123.1, 123.6, 0.9),
        ])
        self.assertAlmostEqual(snapped[0][1], 122.5, delta=0.05)

        class FakeModel:
            def align(self, audio, text, **kwargs):
                self.kwargs = kwargs
                return SimpleNamespace(segments=[
                    SimpleNamespace(words=[("first ", 10.0, 10.5, 0.9), ("line", 10.5, 11.2, 0.9)]),
                    SimpleNamespace(words=[("jumped ", 4.0, 4.5, 0.9), ("back", 4.5, 5.2, 0.9)]),
                    SimpleNamespace(words=[("third ", 12.0, 12.5, 0.9), ("line", 12.5, 13.2, 0.9)]),
                ])

        fake = FakeModel()
        lines = [
            {"t": 10.0, "text": "first line"},
            {"t": 11.5, "text": "jumped back"},
            {"t": 12.0, "text": "third line"},
        ]
        with patch.object(whisper_align, "_load", return_value=fake), \
             patch.object(whisper_align, "_detect_language", return_value="en"), \
             patch.object(whisper_align, "_trim_leading_silence", side_effect=lambda a, *args, **kw: (a, 0.0)):
            aligned = whisper_align.align(lines, np.zeros(16000 * 16, dtype=np.float32), 16000)
        self.assertFalse(fake.kwargs["fast_mode"])
        self.assertEqual(aligned, {0, 2})

    def test_trim_leading_silence_preserves_soft_opening_verse(self):
        import numpy as np
        from ktvibes import whisper_align
        rate = 16000
        # Quiet piano/vocal intro (0.06) at 14..18 s before a loud 1.0 climax at 30..45 s.
        audio = np.zeros(45 * rate, dtype=np.float32)
        audio[14 * rate:18 * rate] = 0.06
        audio[30 * rate:45 * rate] = 1.0
        _, offset = whisper_align._trim_leading_silence(audio, rate, first_lrc_t=13.3)
        self.assertLessEqual(offset, 12.5)

    def test_tighten_segment_words(self):
        import numpy as np
        from ktvibes import whisper_align
        hop_s = 0.02
        # Build synthetic RMS envelope with 20 ms frames (300 s long).
        rms = np.zeros(int(300 / hop_s), dtype=np.float32)
        def active(a, b, amp=0.5):
            rms[int(a / hop_s):int(b / hop_s)] = amp

        # 1) Leading silence on 'They [38.40-39.76]': singing starts at 39.58.
        active(39.58, 40.30)
        t1 = whisper_align._tighten_segment_words(
            [("They ", 38.40, 39.76, 0.8), ("can ", 39.76, 40.00, 0.9), ("say", 40.00, 40.30, 0.9)],
            rms, 0.05, lrc_t=39.20, hop_s=hop_s,
        )
        self.assertGreaterEqual(t1[0][1], 39.50)
        self.assertLessEqual(t1[0][1], 39.60)

        # 2) Trailing silence on 'sorry [241.36-243.72]': singing stops at 242.10.
        active(241.36, 242.10)
        t2 = whisper_align._tighten_segment_words(
            [("sorry", 241.36, 243.72, 0.9)],
            rms, 0.05, lrc_t=241.30, hop_s=hop_s,
        )
        self.assertGreaterEqual(t2[0][2], 242.10)
        self.assertLessEqual(t2[0][2], 242.30)

        # 3) Inter-line gap-dump on word[0] ('I [120.20-123.20]' before 'only [123.20-123.72]', lrc_t=122.79).
        active(120.20, 125.00)
        t3 = whisper_align._tighten_segment_words(
            [("I ", 120.20, 123.20, 0.4), ("only ", 123.20, 123.72, 0.95), ("wanted", 123.72, 124.38, 0.95)],
            rms, 0.05, lrc_t=122.79, hop_s=hop_s,
        )
        self.assertGreater(t3[0][1], 122.0)

        # 4) Sustained 1-word belt ('completely [40.0-42.3]') remains untouched.
        active(40.00, 42.30)
        t4 = whisper_align._tighten_segment_words(
            [("completely", 40.00, 42.30, 0.95)],
            rms, 0.05, lrc_t=40.00, hop_s=hop_s,
        )
        self.assertAlmostEqual(t4[0][1], 40.00)
        self.assertAlmostEqual(t4[0][2], 42.30)

        # 5) Mid-line single-unit word ('sorry' after vowel decay tail + 1.6s silence).
        rms5 = np.zeros(int(300 / hop_s), dtype=np.float32)
        rms5[int(240.40 / hop_s):int(241.36 / hop_s)] = 0.06
        rms5[int(241.36 / hop_s):int(241.54 / hop_s)] = 0.05
        rms5[int(243.16 / hop_s):int(243.72 / hop_s)] = 0.09
        t5 = whisper_align._tighten_segment_words(
            [("I'm ", 240.40, 241.18, 0.8), ("so ", 241.18, 241.36, 0.9), ("sorry ", 241.36, 243.72, 0.9)],
            rms5, 0.007, lrc_t=240.40, hop_s=hop_s,
        )
        self.assertGreaterEqual(t5[2][1], 243.10)

    def test_time_units_waits_for_onset_and_caps_echo_break(self):
        import numpy as np
        from ktvibes import lyrics
        # 50 ms frames: 2 s of leading silence, then 2 s of singing.
        energy = np.zeros(int(20.0 / 0.05), dtype=np.float32)
        energy[int(2.0 / 0.05):int(4.0 / 0.05)] = 1.0
        lines = [
            {"t": 0.0, "text": "(hello world)"},
            {"t": 15.0, "text": "next"},
        ]
        lyrics.time_units(lines, energy)
        units = lines[0]["units"]
        # Leading bracket and first word wait for vocal onset at 2.0 s.
        self.assertGreaterEqual(units[0][1], 1.95)
        self.assertGreaterEqual(units[1][1], 1.95)
        # Echo line before a 15 s break is capped near start + natural (+ 1.0 s max).
        natural = min(4.5, max(1.8, sum(lyrics.weight(u) for u in lyrics.split_units("(hello world)")) * 0.35))
        self.assertLessEqual(units[-1][2], units[0][1] + natural + 1.1)

        # Lead line after an aligned previous line skips brief spillover decay before a long silence.
        spill = np.zeros(int(15.0 / 0.05), dtype=np.float32)
        spill[int(1.0 / 0.05):int(2.2 / 0.05)] = 0.8
        spill[int(6.5 / 0.05):int(10.0 / 0.05)] = 1.0
        spill_lines = [
            {"t": 1.0, "text": "you", "units": [["you", 1.0, 2.0]]},
            {"t": 2.0, "text": "next line"},
            {"t": 11.0, "text": ""},
        ]
        lyrics.time_units(spill_lines, spill)
        self.assertGreaterEqual(spill_lines[1]["units"][0][1], 6.45)

    def test_extend_sustained_line_ends(self):
        import numpy as np
        from ktvibes import whisper_align
        hop_s = 0.02
        rms = np.zeros(int(260.0 / hop_s), dtype=np.float32)
        # 1) Held climax note on 'make' [244.63..244.83], sustained 0.22 RMS until 250.15, next line at 252.75.
        rms[int(244.60 / hop_s):int(250.15 / hop_s)] = 0.22
        # 2) Lead line followed immediately by an echo line at 39.85 -> must NOT extend into the echo.
        rms[int(38.00 / hop_s):int(42.00 / hop_s)] = 0.22
        # 3) Held note interrupted by a 80 ms breath at 101.20..101.28 before a later vocal burst.
        rms[int(100.00 / hop_s):int(101.20 / hop_s)] = 0.22
        rms[int(101.28 / hop_s):int(103.00 / hop_s)] = 0.22
        lines = [
            {"t": 38.0, "text": "lead line", "units": [["lead ", 38.0, 38.5], ["line", 38.5, 39.0]]},
            {"t": 39.85, "text": "(Caught in the undertow)", "units": [["(Caught ", 39.85, 40.3], ["undertow)", 40.3, 42.0]]},
            {"t": 100.0, "text": "breathe here", "units": [["breathe ", 100.0, 100.3], ["here", 100.3, 100.5]]},
            {"t": 105.0, "text": ""},
            {"t": 241.5, "text": "gonna make", "units": [["gonna ", 244.27, 244.63], ["make", 244.63, 244.83]]},
            {"t": 252.59, "text": "final line", "units": [["final ", 252.75, 253.1], ["line", 253.1, 254.0]]},
        ]
        whisper_align._extend_sustained_line_ends(lines, {0, 2, 4}, rms, 0.01, duration=260.0, hop_s=hop_s)
        self.assertGreaterEqual(lines[4]["units"][1][2], 250.0)
        self.assertLessEqual(lines[0]["units"][1][2], 39.75)
        self.assertLessEqual(lines[2]["units"][1][2], 101.25)

    def test_skips_non_spoken_lines_maps_unicode_case_expansion_and_reports_progress(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        import numpy as np
        from ktvibes import whisper_align

        # Turkish 'İ' lowercases to 'i\u0307' (2 code points), so raw char indexes must stay aligned.
        mapped = whisper_align.map_words_to_units(
            "İstanbul geceleri",
            [("istanbul", 1.0, 1.8, 0.9), ("geceleri", 1.8, 2.6, 0.9)],
            lead=0.0,
        )
        self.assertEqual("".join(u[0] for u in mapped), "İstanbul geceleri")
        self.assertAlmostEqual(mapped[0][1], 1.0)
        self.assertGreater(mapped[-1][2], mapped[0][1])
        geceleri_start = next(u[1] for u in mapped if u[0].startswith("g"))
        self.assertAlmostEqual(geceleri_start, 1.8, delta=0.05)

        seen_text = {}
        seen_progress = []

        class FakeModel:
            def align(self, audio, text, **kwargs):
                seen_text["block"] = text
                cb = kwargs.get("progress_callback")
                if cb:
                    cb(5.0, 20.0)
                    cb(15.0, 20.0)
                return SimpleNamespace(segments=[
                    SimpleNamespace(words=[("hello ", 1.0, 1.5, 0.9), ("world", 1.5, 2.0, 0.9)]),
                ])

        lines = [
            {"t": 0.5, "text": "♪"},
            {"t": 1.0, "text": "hello world"},
            {"t": 3.0, "text": "..."},
        ]
        with patch.object(whisper_align, "_load", return_value=FakeModel()), \
             patch.object(whisper_align, "_detect_language", return_value="en"), \
             patch.object(whisper_align, "_trim_leading_silence", side_effect=lambda a, *args, **kw: (a, 0.0)):
            aligned = whisper_align.align(
                lines, np.zeros(16000 * 5, dtype=np.float32), 16000, progress=seen_progress.append
            )
        self.assertEqual(seen_text["block"], "hello world")
        self.assertEqual(aligned, {1})
        self.assertTrue(any(0.1 < p < 0.9 for p in seen_progress))
        self.assertEqual(seen_progress[-1], 1.0)

    def test_standalone_parenthesized_lines_align_and_stay_bounded(self):
        from types import SimpleNamespace
        import numpy as np
        from ktvibes import lyrics, whisper_align

        numb_like = [
            {"t": 34.48, "text": "Put under the pressure of walking in your shoes"},
            {"t": 40.66, "text": "(Caught in the undertow, just caught in the undertow)"},
            {"t": 42.99, "text": "Every step that I take is another mistake to you"},
            {"t": 44.00, "text": "Lead line"},
            {"t": 44.50, "text": "(tight overlap)"},
            {"t": 46.00, "text": "Next line"},
            {"t": 50.00, "text": "(outro line)"},
            {"t": 51.00, "text": ""},
        ]
        self.assertTrue(lyrics.is_standalone_echo(numb_like, 1))
        self.assertFalse(lyrics.is_standalone_echo(numb_like, 4))
        self.assertTrue(lyrics.is_standalone_echo(numb_like, 6))

        split = lyrics.split_echoes([{"t": 10.0, "text": "Lead (echo backing)"}, {"t": 15.0, "text": "Next"}])
        self.assertTrue(split[1].get("split_echo"))
        self.assertFalse(lyrics.is_standalone_echo(split, 1))

        # whisper_align includes standalone parenthesized lines in text_block and skips split/overlapping echoes.
        seen_text = {}
        class FakeModel:
            def align(self, audio, text, **kwargs):
                seen_text["block"] = text
                return SimpleNamespace(segments=[
                    SimpleNamespace(words=[("Put ", 35.0, 35.5, 0.9), ("shoes", 38.0, 39.8, 0.9)]),
                    SimpleNamespace(words=[("(Caught ", 40.2, 40.7, 0.9), ("undertow)", 42.0, 42.9, 0.9)]),
                    SimpleNamespace(words=[("Every ", 43.3, 43.8, 0.9), ("you", 46.0, 48.0, 0.9)]),
                ])

        align_lines = [
            {"t": 34.48, "text": "Put shoes"},
            {"t": 40.66, "text": "(Caught undertow)"},
            {"t": 42.99, "text": "Every you"},
            {"t": 43.20, "text": "(split echo)", "split_echo": True},
        ]
        with patch.object(whisper_align, "_load", return_value=FakeModel()), \
             patch.object(whisper_align, "_detect_language", return_value="en"), \
             patch.object(whisper_align, "_trim_leading_silence", side_effect=lambda a, *args, **kw: (a, 0.0)):
            aligned = whisper_align.align(align_lines, np.zeros(16000 * 50, dtype=np.float32), 16000)
        self.assertEqual(seen_text["block"], "Put shoes\n(Caught undertow)\nEvery you")
        self.assertEqual(aligned, {0, 1, 2})

        # Sequential aligned parenthesized line is not marked `over`; genuine overlap and split_echo still are.
        seq_lines = [
            {"t": 34.48, "text": "Put shoes", "units": [["Put ", 35.0, 35.5], ["shoes", 38.0, 39.8]]},
            {"t": 40.66, "text": "(Caught undertow)", "units": [["(Caught ", 40.2, 40.7], ["undertow)", 42.0, 42.9]]},
            {"t": 42.99, "text": "Every you", "units": [["Every ", 43.3, 43.8], ["you", 46.0, 48.0]]},
        ]
        lyrics.line_starts(seq_lines)
        self.assertEqual([ln.get("over") for ln in seq_lines], [None, None, None])

        ov_lines = [
            {"t": 34.48, "text": "Put shoes", "units": [["Put ", 35.0, 35.5], ["shoes", 38.0, 40.9]]},
            {"t": 40.66, "text": "(Caught undertow)", "units": [["(Caught ", 40.2, 40.7], ["undertow)", 42.0, 42.9]]},
        ]
        lyrics.line_starts(ov_lines)
        self.assertEqual(ov_lines[1].get("over"), 0)

        # Unaligned echo with >= 1.5s slot before next line stays bounded by next_boundary (no 4.5s spillover).
        fb_lines = [
            {"t": 34.48, "text": "Put shoes", "units": [["Put ", 35.0, 35.5], ["shoes", 38.0, 39.8]]},
            {"t": 40.66, "text": "(Caught in the undertow, just caught in the undertow)"},
            {"t": 42.99, "text": "Every step", "units": [["Every ", 43.3, 43.8], ["step", 44.0, 44.5]]},
        ]
        lyrics.time_units(fb_lines, np.ones(int(50 / 0.05), dtype=np.float32))
        self.assertLessEqual(fb_lines[1]["units"][-1][2], 43.35)

class LyricsPipelineGoalsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from ktvibes import lyrics
        lyrics._probe_cache.clear()
        lyrics._probe_rate_limited_until = 0.0

    def tearDown(self):
        from ktvibes import lyrics
        lyrics._probe_cache.clear()
        lyrics._probe_rate_limited_until = 0.0

    def lrclib(self, answer):
        import httpx
        from ktvibes import lyrics
        def handle(request):
            status, body = answer(request.url.path, dict(request.url.params))
            return httpx.Response(status, json=body)
        return patch.object(lyrics, 'lrclib', lambda: httpx.AsyncClient(base_url='https://lrclib.net', transport=httpx.MockTransport(handle)))

    async def test_plain_helpers_fetch_status_and_probe_cache_backoff(self):
        import httpx
        from ktvibes import lyrics

        self.assertTrue(lyrics.has_plain_lyrics("Hello world\nSecond line"))
        self.assertFalse(lyrics.has_plain_lyrics("...\n♪"))
        parsed = lyrics.parse_plain("v1: Hello world\n\n[00:12.00] Second line")
        self.assertEqual(parsed, [{'t': 0.0, 'text': 'Hello world', 'voice': 'v1'}, {'t': 0.0, 'text': 'Second line'}])
        self.assertEqual(
            lyrics.format_lrc([
                {'t': 1.2, 'text': 'One', 'units': [['One', 59.999, 60.5]]},
                {'t': 65.5, 'text': 'Two'},
                {'t': 70.0, 'text': ''},
            ]),
            "[01:00.00] One\n[01:05.50] Two",
        )

        plain_rec = {'id': 11, 'artistName': 'Live', 'trackName': 'Purifier', 'duration': 200.0, 'plainLyrics': 'Line one\nLine two', 'syncedLyrics': None, 'instrumental': False}
        synced_rec = {'id': 12, 'artistName': 'Live', 'trackName': 'Purifier', 'duration': 200.0, 'plainLyrics': 'Line one', 'syncedLyrics': '[00:05.00]Line one', 'instrumental': False}
        inst_rec = {'id': 13, 'artistName': 'Polyphia', 'trackName': 'Playing God', 'duration': 204.0, 'plainLyrics': None, 'syncedLyrics': None, 'instrumental': True}

        with self.lrclib(lambda path, params: (404, {}) if path == '/api/get' else (200, [plain_rec])):
            res_plain = await lyrics.fetch('Live', 'Purifier', 200.0)
        self.assertEqual((res_plain['status'], res_plain['raw'], res_plain['lines'], res_plain['record_id']), ('plain', '', [], 11))
        self.assertEqual(res_plain['plain'], 'Line one\nLine two')

        with self.lrclib(lambda path, params: (404, {}) if path == '/api/get' else (200, [plain_rec, synced_rec])):
            res_synced = await lyrics.fetch('Live', 'Purifier', 200.0)
        self.assertEqual((res_synced['status'], res_synced['raw'], res_synced['record_id']), ('synced', '[00:05.00]Line one', 12))

        with self.lrclib(lambda path, params: (404, {}) if path == '/api/get' else (200, [inst_rec])):
            res_inst = await lyrics.fetch('Polyphia', 'Playing God', 204.0)
        self.assertEqual((res_inst['status'], res_inst['lines']), ('instrumental', []))

        with self.lrclib(lambda path, params: (404, {}) if path == '/api/get' else (200, [])):
            res_none = await lyrics.fetch('Nobody', 'Nothing', 180.0)
        self.assertEqual((res_none['status'], res_none['lines']), ('none', []))

        lyrics._probe_cache.clear()
        calls = []
        def get_hit(path, params):
            calls.append(path)
            return 200, synced_rec
        with self.lrclib(get_hit):
            self.assertEqual(await lyrics.probe('Live', 'Purifier', 200.0), 'synced')
            self.assertEqual(await lyrics.probe('Live', 'Purifier', 200.0), 'synced')
        self.assertEqual(calls, ['/api/get'])

        calls.clear()
        def fallback_plain(path, params):
            calls.append(path)
            return (404, {}) if path == '/api/get' else (200, [plain_rec])
        with self.lrclib(fallback_plain):
            self.assertEqual(await lyrics.probe('Live', 'Purifier', 201.0), 'plain')
        self.assertEqual(calls, ['/api/get', '/api/search'])

        def limited(request):
            return httpx.Response(429, headers={'Retry-After': '10'}, json={})
        with patch.object(lyrics, 'lrclib', lambda: httpx.AsyncClient(base_url='https://lrclib.net', transport=httpx.MockTransport(limited))):
            self.assertEqual(await lyrics.probe('Other', 'Song', 180.0), 'unknown')
        self.assertNotIn(lyrics._probe_key('Other', 'Song', 180.0), lyrics._probe_cache)

    async def test_plain_alignment_and_transcription_gates(self):
        from types import SimpleNamespace
        import numpy as np
        import torch
        from ktvibes import align, whisper_align

        lines = [
            {'t': 0.0, 'text': 'A', 'units': [['A', 10.0, 12.0]]},
            {'t': 0.0, 'text': 'B'},
            {'t': 0.0, 'text': 'C'},
            {'t': 0.0, 'text': 'D', 'units': [['D', 20.0, 22.0]]},
        ]
        whisper_align.interpolate_unaligned(lines, {0, 3}, 30.0)
        self.assertTrue(12.0 <= lines[1]['t'] < lines[2]['t'] < 20.0)

        def fake_word(text, start, end, prob=0.9):
            return SimpleNamespace(word=text, start=start, end=end, probability=prob)
        class FakeWhisperModel:
            def align(self, audio, text, **kwargs):
                return SimpleNamespace(segments=[
                    SimpleNamespace(words=[fake_word('Hello', 1.0, 1.5), fake_word('world', 1.5, 2.0)]),
                    SimpleNamespace(words=[fake_word('Bad', 0.0, 0.01, prob=0.01)]),
                    SimpleNamespace(words=[fake_word('Final', 6.0, 6.5), fake_word('line', 6.5, 7.0)]),
                ])
            def transcribe(self, audio, **kwargs):
                return SimpleNamespace(segments=[
                    SimpleNamespace(text='Thank you for watching', start=0.0, end=2.0, words=[], no_speech_prob=0.9),
                    SimpleNamespace(text='ДИНАМИЧНАЯ МУЗЫКА', start=1.5, end=2.5, words=[fake_word('ДИНАМИЧНАЯ', 1.5, 2.0), fake_word('МУЗЫКА', 2.0, 2.5)], no_speech_prob=0.1),
                    SimpleNamespace(text='[Music]', start=2.0, end=2.5, words=[], no_speech_prob=0.1),
                    SimpleNamespace(text='Hello world', start=2.0, end=3.5, words=[fake_word('Hello', 2.0, 2.7), fake_word('world', 2.7, 3.5)], no_speech_prob=0.05),
                    SimpleNamespace(text='Silent hallucination', start=10.0, end=12.0, words=[fake_word('Silent', 10.0, 11.0), fake_word('hallucination', 11.0, 12.0)], no_speech_prob=0.1),
                    SimpleNamespace(text='Second sung line', start=5.0, end=6.8, words=[fake_word('Second', 5.0, 5.5), fake_word('sung', 5.5, 6.1), fake_word('line', 6.1, 6.8)], no_speech_prob=0.05),
                ])

        t = np.arange(16000 * 14, dtype=np.float32) / 16000.0
        sung = np.zeros_like(t)
        sung[int(1.0 * 16000):int(8.0 * 16000)] = 0.25 * np.sin(2 * np.pi * 220 * t[int(1.0 * 16000):int(8.0 * 16000)])

        plain_lines = [{'t': 0.0, 'text': 'Hello world'}, {'t': 0.0, 'text': 'Middle'}, {'t': 0.0, 'text': 'Final line'}]
        with patch.object(whisper_align, '_load', return_value=FakeWhisperModel()), \
             patch.object(whisper_align, '_detect_language', return_value='en'), \
             patch.object(whisper_align, '_trim_leading_silence', side_effect=lambda a, r, **kw: (a, 0.0)):
            aligned = whisper_align.align_plain(plain_lines, sung, 16000)
        self.assertEqual(aligned, {0, 2})
        self.assertIn('units', plain_lines[0])
        self.assertGreater(plain_lines[1]['t'], plain_lines[0]['units'][-1][2] - 0.01)

        with patch.object(whisper_align, '_load', side_effect=AssertionError('must not load model on silence')):
            with self.assertRaises(ValueError):
                whisper_align.transcribe_vocals(np.zeros(16000 * 10, dtype=np.float32), 16000)
        inst_loud = 0.5 * np.sin(2 * np.pi * 110 * t)
        tiny_bleed = 0.015 * np.sin(2 * np.pi * 220 * t)
        with patch.object(whisper_align, '_load', side_effect=AssertionError('must not load model on instrumental')):
            with self.assertRaises(ValueError):
                whisper_align.transcribe_vocals(tiny_bleed, 16000, no_vocals=inst_loud, no_vocals_rate=16000)

        with patch.object(whisper_align, '_load', return_value=FakeWhisperModel()), \
             patch.object(whisper_align, '_trim_leading_silence', side_effect=lambda a, r, **kw: (a, 0.0)):
            transcribed = whisper_align.transcribe_vocals(sung, 16000)
        self.assertEqual([ln['text'] for ln in transcribed], ['Hello world', 'Second sung line'])
        self.assertTrue(all(ln.get('units') for ln in transcribed))

        with patch.object(whisper_align, 'is_available', return_value=True), \
             patch.object(whisper_align, 'should_use_auto', return_value=False), \
             patch.dict('os.environ', {'KTVIBES_AUTO_TRANSCRIBE': '', 'KTVIBES_WHISPER_MODEL': ''}):
            self.assertTrue(whisper_align.can_transcribe('cpu'))
            self.assertFalse(whisper_align.should_auto_transcribe('cpu'))
            self.assertEqual(whisper_align.model_name('cpu'), whisper_align.CPU_DEFAULT_MODEL)
        with patch.object(whisper_align, 'is_available', return_value=False):
            self.assertFalse(whisper_align.can_transcribe('cpu'))
            self.assertFalse(whisper_align.should_auto_transcribe('cuda:0'))
        with patch.object(whisper_align, 'is_available', return_value=True), \
             patch.object(whisper_align, 'should_use_auto', return_value=False), \
             patch.dict('os.environ', {'KTVIBES_AUTO_TRANSCRIBE': '1'}):
            self.assertTrue(whisper_align.should_auto_transcribe('cpu'))
        with patch.object(whisper_align, 'is_available', return_value=True), \
             patch.object(whisper_align, 'should_use_auto', return_value=True), \
             patch.dict('os.environ', {'KTVIBES_AUTO_TRANSCRIBE': '0', 'KTVIBES_WHISPER_MODEL': ''}):
            self.assertFalse(whisper_align.should_auto_transcribe('cuda:0'))
            self.assertEqual(whisper_align.model_name('cuda:0'), whisper_align.DEFAULT_MODEL)
        with patch.dict('os.environ', {'KTVIBES_WHISPER_MODEL': 'medium'}):
            self.assertEqual(whisper_align.model_name('cpu'), 'medium')
            self.assertEqual(whisper_align.model_name('cuda:0'), 'medium')

        class FakeSpan:
            def __init__(self, start, end, score=0.9):
                self.start, self.end, self.score = start, end, score
        class FakeBundle:
            sample_rate = 16000
            def get_tokenizer(self): return lambda words: words
            def get_aligner(self): return lambda emit, tokens: [[FakeSpan(i * 10, i * 10 + 8)] for i in range(len(tokens))]
        class FakeMMS(torch.nn.Module):
            def __init__(self):
                super().__init__()
                self.p = torch.nn.Parameter(torch.zeros(1))
            def forward(self, x):
                return torch.zeros((1, 50, 29)), None
        mms_lines = [{'t': 0.0, 'text': 'Hello'}, {'t': 0.0, 'text': 'World'}]
        with patch.object(align, '_load', return_value=(FakeBundle(), FakeMMS())):
            mms_aligned = align._align_mms_plain(mms_lines, np.zeros(16000 * 2, dtype=np.float32), 16000)
        self.assertEqual(mms_aligned, {0, 1})
        self.assertTrue(all(ln.get('units') for ln in mms_lines))

    async def test_priority_scheduling_and_gpu_auto_plain_alignment(self):
        from types import SimpleNamespace
        from ktvibes import worker

        state = State()
        none_song = await state.add('aaaaaaaaaaa', 'A', 'No Lyrics', duration=180)
        inst_song = await state.add('bbbbbbbbbbb', 'B', 'Instrumental', duration=180)
        plain_song = await state.add('ccccccccccc', 'C', 'Plain', duration=180)
        synced_song = await state.add('ddddddddddd', 'D', 'Synced', duration=180)
        none_song['lyrics_status'] = 'none'
        inst_song['lyrics_status'] = 'instrumental'
        plain_song['lyrics_status'] = 'plain'
        synced_song['lyrics_status'] = 'synced'

        with patch.object(worker.align, 'is_gpu', return_value=False):
            self.assertIs(worker.next_to_prepare(state), synced_song)
            synced_song['status'] = 'ready'
            self.assertIs(worker.next_to_prepare(state), none_song)
        with patch.object(worker.align, 'is_gpu', return_value=True):
            self.assertIs(worker.next_to_prepare(state), plain_song)
            plain_song['status'] = 'ready'
            self.assertIs(worker.next_to_prepare(state), none_song)

        for on_gpu in (True, False):
            st = State()
            plain_calls = []
            async def plain_fetch(artist, title, duration, hints):
                return {'raw': '', 'lines': [], 'partial': False, 'status': 'plain', 'plain': 'Line one\nLine two', 'record_id': 99}
            def fake_timed_plain(folder, plain_raw, vocals_path, progress=None):
                plain_calls.append(plain_raw)
                return '[00:01.00] Line one\n[00:03.00] Line two', [
                    {'t': 1.0, 'text': 'Line one', 'units': [['Line one', 1.0, 2.0]]},
                    {'t': 3.0, 'text': 'Line two', 'units': [['Line two', 3.0, 4.0]]},
                ]
            with tempfile.TemporaryDirectory() as temp, \
                 patch.object(worker, 'warm_models'), \
                 patch.object(worker, 'fetch_video', lambda *a: None), \
                 patch.object(worker.align, 'is_gpu', return_value=on_gpu), \
                 patch.object(worker.stems, 'ready', return_value=True), \
                 patch.object(worker.stems, 'song_end', return_value=180.0), \
                 patch.object(worker.sf, 'info', return_value=SimpleNamespace(duration=180.0)), \
                 patch.object(worker.lyrics, 'fetch', side_effect=plain_fetch), \
                 patch.object(worker, 'timed_plain_lyrics', side_effect=fake_timed_plain):
                item = await st.add('eeeeeeeeeee', 'A', 'Plain Song', duration=180.0)
                task = asyncio.create_task(worker.run(st, Path(temp)))
                try:
                    async with asyncio.timeout(3):
                        while st.current is not item:
                            await asyncio.sleep(0.01)
                    if on_gpu:
                        self.assertEqual(plain_calls, ['Line one\nLine two'])
                        self.assertEqual(item['lyrics_status'], 'synced')
                        self.assertEqual(item['lyrics_source'], 'plain')
                        self.assertEqual(len(item['lyrics']), 2)
                    else:
                        self.assertEqual(plain_calls, [])
                        self.assertEqual(item['lyrics_status'], 'plain')
                        self.assertEqual(item['lyrics'], [])
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task

    async def test_auto_transcribe_missing_lyrics_and_option_a_cached_miss(self):
        from types import SimpleNamespace
        from ktvibes import worker

        def fake_transcribe(folder, progress=None):
            return '[00:01.00] AI line one\n[00:03.00] AI line two', [
                {'t': 1.0, 'text': 'AI line one', 'units': [['AI line one', 1.0, 2.0]]},
                {'t': 3.0, 'text': 'AI line two', 'units': [['AI line two', 3.0, 4.0]]},
            ]

        async def none_fetch(*args):
            return {'raw': '', 'lines': [], 'partial': False, 'status': 'none'}

        async def inst_fetch(*args):
            return {'raw': '', 'lines': [], 'partial': False, 'status': 'instrumental'}

        async def partial_fetch(*args):
            return {'raw': '', 'lines': [], 'partial': True, 'status': 'none'}

        for auto_on in (True, False):
            st = State()
            calls = []
            with tempfile.TemporaryDirectory() as temp, \
                 patch.object(worker, 'warm_models'), \
                 patch.object(worker, 'fetch_video', lambda *a: None), \
                 patch.object(worker, 'auto_transcribe_enabled', return_value=auto_on), \
                 patch.object(worker.stems, 'song_end', return_value=180.0), \
                 patch.object(worker.sf, 'info', return_value=SimpleNamespace(duration=180.0)), \
                 patch.object(worker.lyrics, 'fetch', side_effect=none_fetch), \
                 patch.object(worker, 'transcribe_song_lyrics', side_effect=lambda f, p=None: (calls.append(f.name) or fake_transcribe(f, p))):
                cache = Path(temp)
                folder = cache / 'fffffffffff'
                folder.mkdir()
                (folder / 'vocals.opus').touch()
                (folder / 'no_vocals.opus').touch()
                item = await st.add('fffffffffff', 'A', 'No Lrc', duration=180.0)
                task = asyncio.create_task(worker.run(st, cache))
                try:
                    async with asyncio.timeout(3):
                        while st.current is not item:
                            await asyncio.sleep(0.01)
                    meta = json.loads((folder / 'meta.json').read_text(encoding='utf-8'))
                    if auto_on:
                        self.assertEqual(calls, ['fffffffffff'])
                        self.assertEqual(item['lyrics_status'], 'synced')
                        self.assertEqual(item['lyrics_source'], 'ai')
                        self.assertTrue(meta.get('ai_lyrics_attempted'))
                    else:
                        self.assertEqual(calls, [])
                        self.assertEqual(item['lyrics_status'], 'none')
                        self.assertEqual(item['lyrics'], [])
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task

        for label, fetcher in (('inst', inst_fetch), ('partial', partial_fetch)):
            st = State()
            calls = []
            with tempfile.TemporaryDirectory() as temp, \
                 patch.object(worker, 'warm_models'), \
                 patch.object(worker, 'fetch_video', lambda *a: None), \
                 patch.object(worker, 'auto_transcribe_enabled', return_value=True), \
                 patch.object(worker.stems, 'song_end', return_value=180.0), \
                 patch.object(worker.sf, 'info', return_value=SimpleNamespace(duration=180.0)), \
                 patch.object(worker.lyrics, 'fetch', side_effect=fetcher), \
                 patch.object(worker, 'transcribe_song_lyrics', side_effect=lambda f, p=None: (calls.append(label) or fake_transcribe(f, p))):
                cache = Path(temp)
                folder = cache / 'ggggggggggg'
                folder.mkdir()
                (folder / 'vocals.opus').touch()
                (folder / 'no_vocals.opus').touch()
                item = await st.add('ggggggggggg', 'A', f'Skip {label}', duration=180.0)
                task = asyncio.create_task(worker.run(st, cache))
                try:
                    async with asyncio.timeout(3):
                        while st.current is not item:
                            await asyncio.sleep(0.01)
                    self.assertEqual(calls, [])
                finally:
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task

        st = State()
        calls = []
        def raise_instrumental(folder, progress=None):
            calls.append(folder.name)
            raise ValueError('This track appears to be instrumental (too little singing detected).')

        with tempfile.TemporaryDirectory() as temp, \
             patch.object(worker, 'warm_models'), \
             patch.object(worker, 'fetch_video', lambda *a: None), \
             patch.object(worker, 'auto_transcribe_enabled', return_value=True), \
             patch.object(worker.stems, 'song_end', return_value=180.0), \
             patch.object(worker.sf, 'info', return_value=SimpleNamespace(duration=180.0)), \
             patch.object(worker.lyrics, 'fetch', side_effect=AssertionError('must reuse cached miss')), \
             patch.object(worker, 'transcribe_song_lyrics', side_effect=raise_instrumental):
            cache = Path(temp)
            folder = cache / 'hhhhhhhhhhh'
            folder.mkdir()
            (folder / 'vocals.opus').touch()
            (folder / 'no_vocals.opus').touch()
            worker.save_meta(folder, {
                'artist': 'A', 'title': 'Cached Miss', 'duration': 180.0,
                'lyrics_identity': ['A', 'Cached Miss'],
                'lyrics_version': worker.LYRICS_VERSION,
                'lyrics_checked': time.time(),
                'lyrics_status': 'none',
            })
            item = await st.add('hhhhhhhhhhh', 'A', 'Cached Miss', duration=180.0)
            task = asyncio.create_task(worker.run(st, cache))
            try:
                async with asyncio.timeout(3):
                    while st.current is not item:
                        await asyncio.sleep(0.01)
                meta = json.loads((folder / 'meta.json').read_text(encoding='utf-8'))
                self.assertEqual(calls, ['hhhhhhhhhhh'])
                self.assertEqual(item['lyrics_status'], 'instrumental')
                self.assertEqual(meta['lyrics_status'], 'instrumental')
                self.assertTrue(meta['ai_lyrics_attempted'])
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task

        with tempfile.TemporaryDirectory() as temp, \
             patch.object(worker, 'warm_models'), \
             patch.object(worker, 'fetch_video', lambda *a: None), \
             patch.object(worker, 'auto_transcribe_enabled', return_value=True), \
             patch.object(worker.stems, 'song_end', return_value=180.0), \
             patch.object(worker.sf, 'info', return_value=SimpleNamespace(duration=180.0)), \
             patch.object(worker.lyrics, 'fetch', side_effect=AssertionError('must reuse cached miss')), \
             patch.object(worker, 'transcribe_song_lyrics', side_effect=AssertionError('must not retry after attempt')):
            st2 = State()
            cache = Path(temp)
            folder = cache / 'iiiiiiiiiii'
            folder.mkdir()
            (folder / 'vocals.opus').touch()
            (folder / 'no_vocals.opus').touch()
            worker.save_meta(folder, {
                'artist': 'A', 'title': 'Attempted', 'duration': 180.0,
                'lyrics_identity': ['A', 'Attempted'],
                'lyrics_version': worker.LYRICS_VERSION,
                'lyrics_checked': time.time(),
                'lyrics_status': 'none',
                'ai_lyrics_attempted': True,
            })
            item = await st2.add('iiiiiiiiiii', 'A', 'Attempted', duration=180.0)
            task = asyncio.create_task(worker.run(st2, cache))
            try:
                async with asyncio.timeout(3):
                    while st2.current is not item:
                        await asyncio.sleep(0.01)
                self.assertEqual(item['lyrics_status'], 'none')
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
