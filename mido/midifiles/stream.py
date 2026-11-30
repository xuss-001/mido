# SPDX-FileCopyrightText: 2026 Ole Martin Bjorndalen <ombdalen@gmail.com>
#
# SPDX-License-Identifier: MIT

"""
Lazy (on-demand) reading of standard MIDI files.

Unlike :class:`~mido.midifiles.midifiles.MidiFile`, which parses every
message in the file up front and stores all of them in memory, the
:class:`MidiStreamReader` in this module only reads from the underlying
file when an iterator is advanced. This makes it possible to browse a
few events of a very large MIDI file without loading the whole file.

The reader works with either a file path (the file is opened and closed
by the reader) or a seekable binary stream provided by the caller (the
reader never closes it). Every iterator keeps its own position in the
file, so several iterators can be advanced in any order without
interfering with each other or with the caller's stream position.
"""

import heapq
from contextlib import contextmanager

from .meta import MetaMessage, meta_charset
from .midifiles import (
    DEFAULT_TEMPO,
    read_byte,
    read_chunk_header,
    read_file_header,
    read_message,
    read_meta_message,
    read_sysex,
    read_variable_int,
)
from .units import tick2second


@contextmanager
def _at_position(infile, position):
    """Temporarily move ``infile`` to ``position``.

    The stream is moved back to where the caller left it when the
    context exits. The context never spans a ``yield`` of parsed data,
    so interleaved iterators always see a stable stream position.
    """
    saved_position = infile.tell()
    infile.seek(position)
    try:
        yield
    finally:
        infile.seek(saved_position)


class MidiStreamTrack:
    """A track located inside a lazily read MIDI file.

    The track itself does not contain any messages. It only records
    where the track chunk starts and how long it is, so that
    :meth:`MidiStreamReader.iter_track` can parse it on demand.
    """

    def __init__(self, index, start, size):
        #: Index of the track within the file (0-based).
        self.index = index
        #: Byte offset of the first byte after the MTrk header.
        self.start = start
        #: Length in bytes of the track chunk data.
        self.size = size

    @property
    def end(self):
        """Byte offset just past the last byte of the track chunk."""
        return self.start + self.size

    def __repr__(self):
        return '{}(index={}, start={}, size={})'.format(
            self.__class__.__name__,
            self.index,
            self.start,
            self.size,
        )


class MidiStreamReader:
    """Read a MIDI file lazily, one message at a time.

    The file header and the locations of the track chunks are read when
    the reader is created, but no track messages are parsed until an
    iterator is advanced. Apart from the next message of each active
    iterator, memory usage grows with the number of tracks rather than
    the number of messages.

    Pass a file path to let the reader open and own the file::

        with MidiStreamReader('song.mid') as reader:
            for msg in reader.iter_track(0):
                ...

    or pass a seekable binary stream. The reader does not close a
    stream it did not open::

        stream = open('song.mid', 'rb')
        reader = MidiStreamReader(file=stream)
        ...
        reader.close()  # stream stays open

    Type 0 and type 1 files support both per-track iteration
    (:meth:`iter_track`) and merged playback-order iteration
    (:meth:`iter_merged`). Type 2 files only support per-track
    iteration, since their tracks are not synchronized.
    """

    def __init__(self, filename=None, file=None, charset='latin1',
                 clip=False):
        if filename is None and file is None:
            raise ValueError('requires filename or file')
        if filename is not None and file is not None:
            raise ValueError(
                'filename and file are mutually exclusive')

        self.clip = clip
        self.charset = charset

        self.tracks = []
        self.type = None
        self.ticks_per_beat = None
        self._closed = False
        self._file = None

        self._close_file = False
        if file is None:
            file = open(filename, 'rb')
            self._close_file = True
        self._file = file

        try:
            position = file.tell()
            file.seek(position)
        except (AttributeError, OSError) as error:
            self.close()
            raise TypeError(
                'file must be a seekable binary stream with seek(), '
                'tell() and read()') from error

        try:
            self._scan()
        except BaseException:
            self.close()
            raise

    def _scan(self):
        """Read the file header and locate every track chunk."""
        with _at_position(self._file, 0):
            (self.type,
             num_tracks,
             self.ticks_per_beat) = read_file_header(self._file)

            for index in range(num_tracks):
                name, size = read_chunk_header(self._file)
                if name != b'MTrk':
                    raise OSError(
                        'no MTrk header at start of track')
                start = self._file.tell()
                self.tracks.append(
                    MidiStreamTrack(index, start, size))
                self._file.seek(size, 1)

    @property
    def closed(self):
        """True once :meth:`close` has been called."""
        return self._closed

    def _check_open(self):
        if self._closed:
            raise ValueError('I/O operation on closed reader')

    def _track_index(self, track):
        if isinstance(track, MidiStreamTrack):
            index = track.index
        else:
            index = track
        if not isinstance(index, int):
            raise TypeError(
                'track must be a track index or MidiStreamTrack')
        if not -len(self.tracks) <= index < len(self.tracks):
            raise IndexError('track index out of range')
        return index

    def _read_event(self, infile, last_status):
        """Read one event from the current stream position.

        Returns ``(message, last_status)``. The message carries its
        delta time in ticks.
        """
        delta = read_variable_int(infile)
        status_byte = read_byte(infile)

        if status_byte < 0x80:
            if last_status is None:
                raise OSError('running status without last_status')
            peek_data = [status_byte]
            status_byte = last_status
        else:
            if status_byte != 0xff:
                # Meta messages don't set running status.
                last_status = status_byte
            peek_data = []

        if status_byte == 0xff:
            with meta_charset(self.charset):
                message = read_meta_message(infile, delta)
        elif status_byte in (0xf0, 0xf7):
            message = read_sysex(infile, delta, self.clip)
        else:
            message = read_message(infile, status_byte, peek_data,
                                   delta, self.clip)
        return message, last_status

    def iter_track(self, track):
        """Iterate over the messages of one track.

        ``track`` is either a track index or one of the objects in
        :attr:`tracks`. Messages are yielded in file order with their
        ``time`` attribute set to the delta time in ticks since the
        previous message, exactly like the tracks of a
        :class:`~mido.midifiles.midifiles.MidiFile`.

        The generator is independent: it keeps its own position and
        running-status state, so it can be interleaved with other
        iterators and re-created from the beginning at any time.
        """
        self._check_open()
        index = self._track_index(track)
        descriptor = self.tracks[index]

        def generate():
            cursor = descriptor.start
            last_status = None
            while cursor < descriptor.end:
                self._check_open()
                with _at_position(self._file, cursor):
                    message, last_status = self._read_event(
                        self._file, last_status)
                    cursor = self._file.tell()
                yield message

        return generate()

    def iter_merged(self):
        """Iterate over all tracks in playback order.

        Only supported for type 0 and type 1 files; type 2 files raise
        :class:`TypeError`. Messages from every track are merged as if
        they belonged to a single track.

        The ``time`` attribute of each yielded message is the number of
        seconds elapsed since the previously yielded message, with
        tempo changes taken into account. Messages at the same absolute
        tick keep their original relative order (track order, then
        order within the track), matching
        :func:`~mido.midifiles.tracks.merge_tracks`.

        The generator only holds the next message of each track, so its
        memory usage scales with the number of tracks rather than the
        total number of messages.
        """
        self._check_open()
        if self.type == 2:
            raise TypeError(
                "can't merge tracks in type 2 (asynchronous) file")

        def generate():
            pending = []
            for index, descriptor in enumerate(self.tracks):
                iterator = self.iter_track(index)
                absolute_tick = 0
                try:
                    message = next(iterator)
                except StopIteration:
                    continue
                absolute_tick += message.time
                if message.type != 'end_of_track':
                    heapq.heappush(
                        pending,
                        (absolute_tick, index, message, iterator))

            tempo = DEFAULT_TEMPO
            previous_tick = 0
            last_tick = 0

            while pending:
                self._check_open()
                absolute_tick, index, message, iterator = \
                    heapq.heappop(pending)
                last_tick = absolute_tick

                delta_ticks = absolute_tick - previous_tick
                if delta_ticks > 0:
                    delta_seconds = tick2second(
                        delta_ticks, self.ticks_per_beat, tempo)
                else:
                    delta_seconds = 0
                yield message.copy(skip_checks=True, time=delta_seconds)
                previous_tick = absolute_tick

                if message.type == 'set_tempo':
                    tempo = message.tempo

                for next_message in iterator:
                    absolute_tick += next_message.time
                    if next_message.type == 'end_of_track':
                        last_tick = max(last_tick, absolute_tick)
                        continue
                    heapq.heappush(
                        pending,
                        (absolute_tick, index, next_message, iterator))
                    break

            # merge_tracks() replaces the per-track end_of_track
            # messages with a single one at the end of the song.
            delta_ticks = last_tick - previous_tick
            if delta_ticks > 0:
                delta_seconds = tick2second(
                    delta_ticks, self.ticks_per_beat, tempo)
            else:
                delta_seconds = 0
            yield MetaMessage('end_of_track', time=delta_seconds)

        return generate()

    def close(self):
        """Release internal resources.

        If the reader opened the file itself from a path, the file is
        closed. A binary stream passed by the caller is left open.
        Calling :meth:`close` more than once is safe.
        """
        if self._closed:
            return
        self._closed = True
        if self._close_file and self._file is not None:
            self._file.close()
        self._file = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
        return False

    def __len__(self):
        return len(self.tracks)

    def __repr__(self):
        return '{}(type={}, ticks_per_beat={}, tracks={})'.format(
            self.__class__.__name__,
            self.type,
            self.ticks_per_beat,
            len(self.tracks),
        )
