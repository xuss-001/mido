# SPDX-FileCopyrightText: 2026 Mido contributors
#
# SPDX-License-Identifier: MIT

import io
import tracemalloc

import pytest

from mido import Message, MetaMessage, MidiFile, MidiFileReader, MidiTrack


def save_file(mid):
    file = io.BytesIO()
    mid.save(file=file)
    file.seek(0)
    return file


def make_file(type=1, ticks_per_beat=480, tracks=None):
    return MidiFile(
        type=type,
        ticks_per_beat=ticks_per_beat,
        tracks=tracks if tracks is not None else [MidiTrack()])


def test_iter_track_returns_delta_ticks():
    track = MidiTrack([
        Message('program_change', program=1, time=0),
        Message('note_on', note=60, velocity=64, time=12),
        Message('note_off', note=60, velocity=64, time=34),
    ])
    reader = MidiFileReader(file=save_file(make_file(tracks=[track])))

    assert list(reader.iter_track(0)) == list(track) + [
        MetaMessage('end_of_track')]


def test_track_views_are_reiterable():
    track = MidiTrack([
        Message('note_on', note=60, velocity=64, time=5),
        Message('note_off', note=60, velocity=64, time=7),
    ])
    reader = MidiFileReader(file=save_file(make_file(tracks=[track])))
    track_reader = reader.tracks[0]

    assert list(track_reader) == list(track_reader)
    assert len(reader.tracks) == 1
    assert reader.num_tracks == reader.track_count == 1


def test_accepts_path_or_stream():
    data = save_file(make_file()).getvalue()

    reader = MidiFileReader(io.BytesIO(data))

    assert reader.format == reader.type == 1
    assert list(reader.iter_track(0))[-1].type == 'end_of_track'


def test_merged_matches_midifile_and_accounts_for_tempo():
    track = MidiTrack([
        Message('note_on', note=60, velocity=64, time=0),
        MetaMessage('set_tempo', tempo=1000000, time=480),
        Message('note_off', note=60, velocity=64, time=480),
    ])
    data = save_file(make_file(tracks=[track]))
    expected = list(MidiFile(file=io.BytesIO(data.getvalue())))
    reader = MidiFileReader(file=data)

    actual = list(reader)

    assert [msg.type for msg in actual] == [msg.type for msg in expected]
    assert [msg.time for msg in actual] == pytest.approx(
        [msg.time for msg in expected])
    assert [msg.time for msg in actual] == pytest.approx([0, 0.5, 1.0, 0])


def test_merged_preserves_same_tick_order():
    track0 = MidiTrack([
        Message('note_on', note=1, velocity=1, time=0),
        Message('note_on', note=2, velocity=1, time=0),
    ])
    track1 = MidiTrack([
        Message('note_on', note=3, velocity=1, time=0),
        Message('note_on', note=4, velocity=1, time=0),
    ])
    reader = MidiFileReader(
        file=save_file(make_file(tracks=[track0, track1])))

    notes = [msg.note for msg in reader if msg.type == 'note_on']

    assert notes == [1, 2, 3, 4]


def test_merged_type_zero_file():
    track = MidiTrack([
        Message('note_on', note=60, velocity=64, time=0),
        Message('note_off', note=60, velocity=64, time=96),
    ])
    reader = MidiFileReader(
        file=save_file(make_file(type=0, tracks=[track])))

    assert [msg.type for msg in reader] == [
        'note_on', 'note_off', 'end_of_track']


def test_type_two_supports_tracks_but_not_merge():
    tracks = [
        MidiTrack([Message('note_on', note=60, time=0)]),
        MidiTrack([Message('note_on', note=64, time=0)]),
    ]
    reader = MidiFileReader(
        file=save_file(make_file(type=2, tracks=tracks)))

    assert [msg.note for msg in reader.iter_track(0)
            if msg.type == 'note_on'] == [60]
    assert [msg.note for msg in reader.iter_track(1)
            if msg.type == 'note_on'] == [64]
    with pytest.raises(TypeError):
        iter(reader)
    with pytest.raises(TypeError):
        reader.iter_merged()


def test_interleaved_iterators_on_same_track_are_independent():
    track = MidiTrack([
        Message('note_on', note=60, velocity=64, time=1),
        Message('note_on', note=61, velocity=64, time=2),
        Message('note_on', note=62, velocity=64, time=3),
    ])
    reader = MidiFileReader(file=save_file(make_file(tracks=[track])))
    first = reader.iter_track(0)
    second = reader.iter_track(0)

    assert next(first).note == 60
    assert next(second).note == 60
    assert next(first).note == 61
    assert next(first).note == 62
    assert next(second).note == 61
    assert next(second).note == 62


def test_interleaved_tracks_are_independent():
    track0 = MidiTrack([
        Message('note_on', note=60, velocity=64, time=1),
        Message('note_on', note=61, velocity=64, time=2),
    ])
    track1 = MidiTrack([
        Message('note_on', note=70, velocity=64, time=3),
        Message('note_on', note=71, velocity=64, time=4),
    ])
    reader = MidiFileReader(
        file=save_file(make_file(tracks=[track0, track1])))
    iter0 = reader.iter_track(0)
    iter1 = reader.iter_track(1)

    assert next(iter0).note == 60
    assert next(iter1).note == 70
    assert next(iter0).note == 61
    assert next(iter1).note == 71


def test_readers_can_share_a_caller_stream():
    track0 = MidiTrack([Message('note_on', note=60, time=0)])
    track1 = MidiTrack([Message('note_on', note=64, time=0)])
    stream = save_file(make_file(tracks=[track0, track1]))
    reader0 = MidiFileReader(file=stream)
    reader1 = MidiFileReader(file=stream)

    iter0 = reader0.iter_track(0)
    iter1 = reader1.iter_track(1)

    assert next(iter0).note == 60
    assert next(iter1).note == 64
    assert next(iter0).type == 'end_of_track'
    assert next(iter1).type == 'end_of_track'


def test_early_stop_then_restart():
    track = MidiTrack([
        Message('note_on', note=60, velocity=64, time=1),
        Message('note_on', note=61, velocity=64, time=2),
        Message('note_on', note=62, velocity=64, time=3),
    ])
    reader = MidiFileReader(file=save_file(make_file(tracks=[track])))

    first = reader.iter_track(0)
    assert next(first).note == 60
    assert next(first).note == 61
    del first

    assert [msg.note for msg in reader.iter_track(0)
            if msg.type == 'note_on'] == [60, 61, 62]

    first_merged = iter(reader)
    assert next(first_merged).note == 60
    del first_merged
    assert [msg.note for msg in reader if msg.type == 'note_on'] == [
        60, 61, 62]


def test_close_does_not_close_caller_stream():
    stream = save_file(make_file())
    reader = MidiFileReader(file=stream)

    reader.close()
    reader.close()

    assert reader.closed
    assert reader.file is None
    assert not stream.closed


def test_close_closes_own_file(tmp_path):
    path = tmp_path / 'test.mid'
    make_file().save(path)
    reader = MidiFileReader(path)
    internal_file = reader.file

    reader.close()

    assert internal_file.closed
    assert reader.file is None
    with pytest.raises(ValueError):
        reader.iter_track(0)


def test_context_manager_closes_reader():
    stream = save_file(make_file())
    with MidiFileReader(file=stream) as reader:
        assert reader.type == 1

    assert reader.closed
    assert not stream.closed


class TrackingStream(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.bytes_read = 0

    def read(self, size=-1):
        data = super().read(size)
        self.bytes_read += len(data)
        return data


def test_first_merged_message_does_not_parse_whole_file():
    track0 = MidiTrack([
        Message('note_on', note=60, velocity=64, time=0)])
    track1 = MidiTrack([
        Message('note_on', note=64, velocity=64, time=0)])
    for _ in range(5000):
        track1.append(Message('note_on', note=65, velocity=64, time=1))

    data = save_file(make_file(tracks=[track0, track1])).getvalue()
    stream = TrackingStream(data)
    reader = MidiFileReader(file=stream)

    assert next(iter(reader)).note == 60
    assert stream.bytes_read < len(data) // 10


def _reader_peak_for_track_events(count):
    track = MidiTrack(
        Message('note_on', note=60, velocity=64, time=1)
        for _ in range(count))
    data = save_file(make_file(tracks=[track])).getvalue()

    tracemalloc.start()
    try:
        reader = MidiFileReader(file=io.BytesIO(data))
        for msg in reader.iter_track(0):
            pass
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    return peak


def test_memory_does_not_scale_with_event_count():
    small_peak = _reader_peak_for_track_events(100)
    large_peak = _reader_peak_for_track_events(20000)

    assert large_peak < small_peak * 2 + 100000
