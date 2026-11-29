# SPDX-FileCopyrightText: 2026 Mido contributors
#
# SPDX-License-Identifier: MIT

import io
import struct

import pytest

from mido import (
    Message,
    MetaMessage,
    MidiFile,
    MidiFileError,
    MidiFileTruncationError,
    UnknownMetaMessage,
)


def make_midi(tracks, type=1):
    data = bytearray()
    data.extend(b'MThd')
    data.extend(struct.pack('>Lhhh', 6, type, len(tracks), 480))
    for track_data in tracks:
        data.extend(b'MTrk')
        data.extend(struct.pack('>L', len(track_data)))
        data.extend(track_data)
    return bytes(data)


def read_error(data, stream=None):
    if stream is None:
        stream = io.BytesIO(data)
    with pytest.raises(MidiFileError) as exc_info:
        MidiFile(file=stream)
    return exc_info.value


class ShortReadStream:
    """Binary stream without seek(), tell(), or full-size reads."""

    def __init__(self, data, chunk_size):
        self.data = data
        self.chunk_size = chunk_size
        self.position = 0

    def read(self, size=-1):
        if size < 0:
            size = len(self.data) - self.position
        size = min(size, self.chunk_size, len(self.data) - self.position)
        start = self.position
        self.position += size
        return self.data[start:self.position]


def make_legal_file():
    track = MidiFile(type=0).add_track()
    track.append(Message('note_on', note=60, velocity=64, time=0))
    track.append(Message('note_on', note=62, velocity=63, time=1))
    track.append(MetaMessage('track_name', name='Test', time=0))
    track.append(UnknownMetaMessage(0x60, data=(1, 2, 3), time=0))
    track.append(Message('sysex', data=(1, 2, 3), time=0))
    track.append(MetaMessage('end_of_track', time=0))

    output = io.BytesIO()
    MidiFile(type=0, tracks=[track]).save(file=output)
    return output.getvalue()


def test_variable_length_integer_longer_than_four_bytes():
    error = read_error(make_midi([[0x80, 0x80, 0x80, 0x80]]))

    assert error.reason == 'variable_int_too_long'
    assert error.track_number == 0
    assert error.track_position == 0
    assert error.file_position == 22
    assert error.points_to == 'field'
    assert 'track 0' in str(error)
    assert 'track byte offset 0' in str(error)
    assert 'file byte offset 22' in str(error)
    assert 'offending field' in str(error)


def test_known_meta_message_rejects_invalid_payload_length():
    track = [0x00, 0xff, 0x51, 0x04, 0x00, 0x00, 0x00, 0x00]
    error = read_error(make_midi([track]))

    assert error.reason == 'invalid_meta_length'
    assert error.track_number == 0
    assert error.track_position == 3
    assert error.file_position == 25
    assert error.points_to == 'field'
    assert 'set_tempo' in str(error)
    assert 'expected 3' in str(error)


def test_unknown_meta_message_length_is_not_restricted():
    track = [0x00, 0xff, 0x60, 0x04, 0x01, 0x02, 0x03, 0x04]
    midi = MidiFile(file=io.BytesIO(make_midi([track])))

    assert midi.tracks[0] == [
        UnknownMetaMessage(0x60, data=(1, 2, 3, 4))]


def test_running_status_is_preserved():
    track = [
        0x00, 0x90, 0x3c, 0x40,
        0x01, 0x3e, 0x3f,
        0x00, 0xff, 0x2f, 0x00,
    ]
    midi = MidiFile(file=io.BytesIO(make_midi([track])))

    assert midi.tracks[0] == [
        Message('note_on', note=60, velocity=64, time=0),
        Message('note_on', note=62, velocity=63, time=1),
        MetaMessage('end_of_track', time=0),
    ]


@pytest.mark.parametrize(
    'track,length_position',
    [
        ([0x00, 0xff, 0x01, 0x7f], 3),
        ([0x00, 0xf0, 0x7f], 2),
        ([0x00, 0x90, 0x3c], 0),
    ])
def test_forged_event_length_does_not_read_adjacent_track(
        track, length_position):
    next_track = [0x00, 0xff, 0x2f, 0x00]
    error = read_error(make_midi([track, next_track]))
    next_track_start = 22 + len(track) + 8

    assert error.reason == 'track_length_exceeded'
    assert error.track_number == 0
    assert error.track_position == length_position
    assert error.file_position == 22 + length_position
    assert error.file_position < next_track_start


def test_error_in_second_track_has_absolute_and_track_positions():
    first_track = [0x00, 0xff, 0x2f, 0x00]
    second_track = [0x00, 0xff, 0x51, 0x04, 0x00, 0x00, 0x00, 0x00]
    second_track_start = 14 + 8 + len(first_track) + 8

    error = read_error(make_midi([first_track, second_track]))

    assert error.reason == 'invalid_meta_length'
    assert error.track_number == 1
    assert error.track_position == 3
    assert error.file_position == second_track_start + 3


@pytest.mark.parametrize('chunk_size', [1, 2, 3, 7])
def test_legal_file_reads_from_short_read_stream(chunk_size):
    data = make_legal_file()

    expected = MidiFile(file=io.BytesIO(data))
    actual = MidiFile(file=ShortReadStream(data, chunk_size))

    assert actual.tracks == expected.tracks


def test_error_positions_are_identical_for_file_and_short_read_stream():
    first_track = [0x00, 0xff, 0x2f, 0x00]
    second_track = [0x00, 0xff, 0x51, 0x04, 0x00, 0x00, 0x00, 0x00]
    data = make_midi([first_track, second_track])

    file_error = read_error(data)
    stream_error = read_error(
        data, stream=ShortReadStream(data, chunk_size=1))

    assert file_error.track_number == stream_error.track_number
    assert file_error.track_position == stream_error.track_position
    assert file_error.file_position == stream_error.file_position
    assert file_error.points_to == stream_error.points_to
    assert file_error.reason == stream_error.reason
    assert str(file_error) == str(stream_error)


def test_every_truncated_track_prefix_reports_missing_byte():
    data = make_legal_file()
    track_data_start = data.index(b'MTrk') + 8

    for cut in range(track_data_start, len(data)):
        truncated = data[:cut]
        file_error = read_error(truncated)
        stream_error = read_error(
            truncated, stream=ShortReadStream(truncated, chunk_size=1))

        for error in [file_error, stream_error]:
            assert isinstance(error, MidiFileTruncationError)
            assert error.reason == 'truncated'
            assert error.points_to == 'missing data'
            assert error.track_number == 0
            assert error.file_position == cut
            assert error.track_position == cut - track_data_start
            assert 'first missing data byte' in str(error)
