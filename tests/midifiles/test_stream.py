# SPDX-FileCopyrightText: 2026 Ole Martin Bjorndalen <ombdalen@gmail.com>
#
# SPDX-License-Identifier: MIT

import io
import os
import tempfile

import pytest

from mido import (
    Message,
    MetaMessage,
    MidiFile,
    MidiStreamReader,
    MidiStreamTrack,
    MidiTrack,
    bpm2tempo,
)


def make_file(type=1, tracks=(), ticks_per_beat=480):
    mid = MidiFile(type=type, ticks_per_beat=ticks_per_beat)
    for messages in tracks:
        mid.tracks.append(MidiTrack(messages))
    buffer = io.BytesIO()
    mid.save(file=buffer)
    return buffer.getvalue()


def sample_tracks():
    return [
        [
            MetaMessage('track_name', name='first', time=0),
            MetaMessage('set_tempo', tempo=bpm2tempo(60), time=0),
            Message('note_on', note=60, time=0),
            Message('note_off', note=60, time=480),
            MetaMessage('set_tempo', tempo=bpm2tempo(240), time=0),
            Message('note_on', note=62, time=480),
            Message('note_off', note=62, time=240),
        ],
        [
            # First event shares its tick with the first note of track 0.
            Message('note_on', note=72, time=0),
            Message('note_off', note=72, time=960),
        ],
    ]


def open_reader(data, **kwargs):
    return MidiStreamReader(file=io.BytesIO(data), **kwargs)


def test_header_and_track_descriptors():
    data = make_file(type=1, tracks=sample_tracks())
    reader = open_reader(data)

    assert reader.type == 1
    assert reader.ticks_per_beat == 480
    assert len(reader) == 2
    assert isinstance(reader.tracks[0], MidiStreamTrack)
    assert [track.index for track in reader.tracks] == [0, 1]
    # Chunks are contiguous: each track starts right after the previous.
    first = reader.tracks[0]
    second = reader.tracks[1]
    # Each chunk has an 8-byte header between data regions.
    assert first.end + 8 == second.start
    assert second.end == len(data)


def test_iter_track_matches_midifile():
    data = make_file(type=1, tracks=sample_tracks())
    reference = MidiFile(file=io.BytesIO(data))
    reader = open_reader(data)

    for index, track in enumerate(reference.tracks):
        # Delta times in ticks, identical to MidiFile tracks.
        assert list(reader.iter_track(index)) == list(track)

    # Passing a descriptor object works too.
    assert list(reader.iter_track(reader.tracks[1])) == \
        list(reference.tracks[1])
    # Negative indexing is supported.
    assert list(reader.iter_track(-1)) == list(reference.tracks[-1])


def test_iter_track_running_status():
    # Mido writes consecutive same-status messages using running status.
    data = make_file(tracks=[[
        Message('note_on', note=60, time=0),
        Message('note_on', note=62, time=10),
        Message('note_off', note=60, time=10),
        Message('note_off', note=62, time=10),
    ]])
    reference = MidiFile(file=io.BytesIO(data))
    reader = open_reader(data)
    assert list(reader.iter_track(0)) == list(reference.tracks[0])


def test_iter_merged_matches_midifile():
    data = make_file(type=1, tracks=sample_tracks())
    reference = MidiFile(file=io.BytesIO(data))
    reader = open_reader(data)

    merged = list(reader.iter_merged())
    expected = list(reference)
    assert [type(message) for message in merged] == \
        [type(message) for message in expected]
    assert merged == expected


def test_merged_tempo_timing():
    data = make_file(tracks=sample_tracks())
    reader = open_reader(data)
    times = [message.time for message in reader.iter_merged()]

    # 60 BPM means 1 beat == 1 second, then 240 BPM means 0.25 s/beat.
    assert times[0] == 0          # track_name
    assert times[1] == 0          # set_tempo
    assert times[2] == 0          # note_on track 0
    assert times[3] == 0          # simultaneous note_on track 1
    assert times[4] == pytest.approx(1.0)       # 480 ticks @ 60 BPM
    assert times[5] == 0          # set_tempo at the same tick
    assert times[6] == pytest.approx(0.25)      # 480 ticks @ 240 BPM
    assert sum(times) == pytest.approx(
        sum(message.time for message in MidiFile(file=io.BytesIO(data))))


def test_simultaneous_events_keep_order():
    data = make_file(tracks=sample_tracks())
    reader = open_reader(data)
    merged = list(reader.iter_merged())

    first_notes = [message for message in merged
                   if message.type == 'note_on' and message.time == 0]
    # Track 0's event comes before track 1's event (stable track order).
    assert [message.note for message in first_notes] == [60, 72]


def test_type_0_supports_both_iterations():
    tracks = sample_tracks()
    data = make_file(type=0, tracks=[tracks[0]])
    reference = MidiFile(file=io.BytesIO(data))
    reader = open_reader(data)

    assert reader.type == 0
    assert len(reader) == 1
    assert list(reader.iter_track(0)) == list(reference.tracks[0])
    assert list(reader.iter_merged()) == list(reference)


def test_type_2_only_per_track():
    data = make_file(type=2, tracks=sample_tracks())
    reference = MidiFile(file=io.BytesIO(data))
    reader = open_reader(data)

    assert reader.type == 2
    for index in range(2):
        assert list(reader.iter_track(index)) == \
            list(reference.tracks[index])
    with pytest.raises(TypeError):
        list(reader.iter_merged())


def test_empty_file():
    data = make_file(type=1, tracks=[])
    reader = open_reader(data)
    assert len(reader) == 0
    assert list(reader.iter_merged()) == \
        [MetaMessage('end_of_track', time=0)]


def test_multiple_iterators_same_track_are_independent():
    data = make_file(tracks=sample_tracks())
    reference = MidiFile(file=io.BytesIO(data))
    reader = open_reader(data)

    first = reader.iter_track(0)
    second = reader.iter_track(0)

    first_head = [next(first) for _ in range(3)]
    second_head = [next(second) for _ in range(2)]

    assert second_head == list(reference.tracks[0])[:2]
    assert list(second) == list(reference.tracks[0])[2:]
    assert first_head == list(reference.tracks[0])[:3]
    assert list(first) == list(reference.tracks[0])[3:]


def test_interleaved_iterators_do_not_interfere():
    data = make_file(tracks=sample_tracks())
    reference = MidiFile(file=io.BytesIO(data))
    reader = open_reader(data)

    per_track = [reader.iter_track(i) for i in range(2)]
    merged = reader.iter_merged()
    collected = [[], []]

    # Advance all iterators round-robin, including two merged consumers.
    merged_again = reader.iter_merged()
    for _ in range(2):
        for index, iterator in enumerate(per_track):
            collected[index].append(next(iterator))
        next(merged)
        next(merged_again)

    for index, iterator in enumerate(per_track):
        collected[index].extend(iterator)
        assert collected[index] == list(reference.tracks[index])
    # The partially consumed merged iterators can be resumed, and a
    # freshly created merged iterator yields the complete song.
    resumed = list(merged)
    assert len(resumed) > 0
    assert list(reader.iter_merged()) == list(reference)
    assert list(reader.iter_merged()) == list(reference)


def test_caller_stream_position_is_preserved():
    data = make_file(tracks=sample_tracks())
    stream = io.BytesIO(data)
    stream.seek(7)
    reader = MidiStreamReader(file=stream)
    assert stream.tell() == 7

    iterator = reader.iter_track(0)
    for _ in range(3):
        next(iterator)
        assert stream.tell() == 7
    list(reader.iter_merged())
    assert stream.tell() == 7
    reader.close()
    assert stream.tell() == 7


def test_early_stop_allows_full_re_traversal():
    data = make_file(tracks=sample_tracks())
    reference = MidiFile(file=io.BytesIO(data))
    reader = open_reader(data)

    iterator = reader.iter_track(0)
    for _ in range(2):
        next(iterator)
    iterator.close()
    assert list(reader.iter_track(0)) == list(reference.tracks[0])

    merged = reader.iter_merged()
    next(merged)
    merged.close()
    assert list(reader.iter_merged()) == list(reference)


def test_path_reader_opens_and_closes_its_file():
    data = make_file(tracks=sample_tracks())
    with tempfile.NamedTemporaryFile(suffix='.mid', delete=False) as handle:
        handle.write(data)
        path = handle.name
    try:
        reader = MidiStreamReader(path)
        internal = reader._file
        assert not internal.closed
        reference = MidiFile(path)
        assert list(reader.iter_track(0)) == list(reference.tracks[0])
        reader.close()
        assert internal.closed
        # Closing twice is harmless.
        reader.close()

        with MidiStreamReader(path) as context_reader:
            assert list(context_reader.iter_merged()) == list(reference)
        assert context_reader.closed
    finally:
        os.unlink(path)


def test_caller_stream_is_not_closed():
    data = make_file(tracks=sample_tracks())
    stream = io.BytesIO(data)
    reader = MidiStreamReader(file=stream)
    reader.close()
    assert reader.closed
    assert not stream.closed
    # The caller can still use the stream.
    stream.seek(0)
    assert stream.read(4) == b'MThd'


def test_operations_after_close_raise():
    data = make_file(tracks=sample_tracks())
    reader = open_reader(data)
    reader.close()
    with pytest.raises(ValueError):
        next(reader.iter_track(0))
    with pytest.raises(ValueError):
        next(reader.iter_merged())


def test_iterator_started_before_close_raises_cleanly():
    data = make_file(tracks=sample_tracks())
    reader = open_reader(data)
    track_iterator = reader.iter_track(0)
    merged_iterator = reader.iter_merged()
    next(track_iterator)
    next(merged_iterator)
    reader.close()
    with pytest.raises(ValueError):
        next(track_iterator)
    with pytest.raises(ValueError):
        next(merged_iterator)


def test_corrupt_file_does_not_leak_owned_file():
    with tempfile.NamedTemporaryFile(suffix='.mid', delete=False) as handle:
        handle.write(b'this is not a midi file')
        path = handle.name
    try:
        with pytest.raises(OSError):
            MidiStreamReader(path)
        # The file can be removed, proving no descriptor is held open.
        os.unlink(path)
    finally:
        if os.path.exists(path):
            os.unlink(path)


def test_constructor_arguments_validated():
    with pytest.raises(ValueError):
        MidiStreamReader()
    with pytest.raises(ValueError):
        MidiStreamReader(filename='song.mid', file=io.BytesIO())


def test_non_seekable_stream_rejected_and_left_open():
    class NonSeekable(io.RawIOBase):
        def readable(self):
            return True

        def read(self, size=-1):
            return b''

    stream = NonSeekable()
    with pytest.raises(TypeError):
        MidiStreamReader(file=stream)
    assert not stream.closed


def test_invalid_track_index():
    data = make_file(tracks=sample_tracks())
    reader = open_reader(data)
    with pytest.raises(IndexError):
        reader.iter_track(99)
    with pytest.raises(TypeError):
        reader.iter_track('not a track')


class CountingStream(io.BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.bytes_read = 0

    def read(self, size=-1):
        result = super().read(size)
        self.bytes_read += len(result)
        return result


def big_file(events_per_track):
    messages = []
    for number in range(events_per_track):
        messages.append(Message('note_on', note=60, time=10))
        messages.append(Message('note_off', note=60, time=10))
    # Three tracks so per-track heap retention stays visible.
    return make_file(tracks=[messages, messages, messages])


def test_memory_does_not_grow_with_event_count():
    small = big_file(100)
    large = big_file(10000)
    assert len(large) > 10 * len(small)

    def consume_prefix(data):
        stream = CountingStream(data)
        reader = MidiStreamReader(file=stream)
        iterator = reader.iter_merged()
        for _ in range(20):
            next(iterator)
        # Bytes touched to reach the 20th event must be independent of
        # the total file size (on-demand parsing, no up-front load).
        read_after_prefix = stream.bytes_read
        reader.close()
        return read_after_prefix

    small_read = consume_prefix(small)
    large_read = consume_prefix(large)

    # Both files start with identical event layouts, so reaching the
    # same event reads essentially the same small number of bytes.
    assert abs(large_read - small_read) < 64
    assert large_read < len(large) // 100


def test_first_message_is_available_without_reading_whole_file():
    messages = []
    for number in range(5000):
        messages.append(Message('note_on', note=60, time=1))
        messages.append(Message('note_off', note=60, time=1))
    data = make_file(tracks=[messages])

    stream = CountingStream(data)
    reader = MidiStreamReader(file=stream)
    iterator = reader.iter_track(0)

    first = next(iterator)
    assert first == Message('note_on', note=60, time=1)
    # Only a small prefix of the track has been touched.
    assert stream.bytes_read < len(data) // 10

    merged = reader.iter_merged()
    stream.bytes_read = 0
    next(merged)
    assert stream.bytes_read < len(data) // 10
    reader.close()
