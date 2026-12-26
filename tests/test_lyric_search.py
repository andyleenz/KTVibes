"""Search timing quality must not outrank a different song or artist."""
import httpx
import pytest
from ktvibes import lyrics

ENHANCED = '[00:01.00]<00:01.00>Hello <00:02.00>world<00:03.00>'


@pytest.mark.parametrize('raw,expected', [
    (ENHANCED, True),
    ('[00:01.00]<00:01.00>Hello<00:02.00> <00:02.50>world<00:03.00>', True),
    ('[00:01.00]Hello world', False),
    ('Hello <00:01.00>world', False),
    ('[00:01.00]<00:01.00>  <00:02.00>', False),
    ('[00:01.00]<00:03.00>Hello<00:02.00>world<00:01.00>', False),
    ('[00:01.00][00:05.00]<00:01.00>Hello<00:02.00>', False),
    ('[00:00.00]Intro\n' + ENHANCED, True),
])
def test_enhanced_requires_parsed_usable_word_timing(raw, expected):
    assert bool(lyrics.enhanced_sync(raw)) is expected


def test_search_rank_orders_identity_then_quality_then_duration():
    def record(identifier, *, duration=240, title='Song', artist='Artist', synced='[00:01.00]Hello world'):
        return dict(id=identifier, trackName=title, artistName=artist, duration=duration, syncedLyrics=synced)

    records = [
        record(1, duration=242, synced=ENHANCED),
        record(2, duration=241, synced=ENHANCED),
        record(3, duration=240, synced='[00:01.00]Hello world'),
        record(4, duration=240, synced=None),
        record(5, duration=239, synced='[00:01.00]Hello world'),
        record(6, title='Another Song', synced=ENHANCED),
        record(7, artist='Other Artist', synced=ENHANCED),
        record(8, duration=None, synced=ENHANCED),
        record(9, duration=300, synced=ENHANCED),
    ]
    ranked = sorted(records, key=lambda c: lyrics.search_rank(c, 'Artist', 'Song', 240))
    assert [r['id'] for r in ranked] == [2, 1, 9, 8, 3, 5, 4, 7, 6]


def test_search_rank_matches_bilingual_and_punctuation_variants():
    first = dict(id=1, trackName='Song', artistName='아이유', duration=245, syncedLyrics='[00:01.00]Hello')
    second = dict(id=2, trackName='Song', artistName='IU', duration=240, syncedLyrics=ENHANCED)
    other = dict(id=3, trackName='Song', artistName='Someone Else', duration=240, syncedLyrics=ENHANCED)
    ranked = sorted([other, first, second], key=lambda c: lyrics.search_rank(c, '아이유(IU)', 'Song', 240))
    assert [r['id'] for r in ranked] == [2, 1, 3]


async def test_search_returns_all_synced_records_for_caller_to_rank(monkeypatch):
    records = [
        dict(id=i, trackName='Other' if i < 25 else 'Song', artistName='Artist',
             duration=240 + (i if i < 25 else 30), syncedLyrics='[00:01.00]Line')
        for i in range(26)
    ] + [dict(id=99, trackName='Song', artistName='Artist', duration=240, syncedLyrics=None)]
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=records))
    monkeypatch.setattr(lyrics, 'lrclib', lambda: httpx.AsyncClient(transport=transport, base_url='https://lyrics.test'))
    found = await lyrics.search('Song', 240)
    assert len(found) == 26
    assert 99 not in [r['id'] for r in found]
    assert lyrics.search_rank(found[-1], 'Artist', 'Song', 240) < lyrics.search_rank(found[0], 'Artist', 'Song', 240)
