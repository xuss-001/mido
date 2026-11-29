# SPDX-FileCopyrightText: 2026 Mido contributors
#
# SPDX-License-Identifier: MIT

"""On-demand reading of Standard MIDI Files.

Unlike :class:`mido.MidiFile`, the reader in this module does not load
messages until an iterator asks for them. The file is still indexed up
front so that every track can be read independently.
"""

import heapq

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

__all__ = ['MidiFileReader']


class _TrackIterator:
    """Read one track incrementally from a shared seekable stream."""

    def __init__(self, reader, start, end):
        self._reader = reader
        self._position = start
        self._end = end
        self._last_status = None

    def __iter__(self):
        return self

    def __next__(self):
        reader = self._reader
        reader._ensure_open()

        if self._position >= self._end:
            raise StopIteration

        infile = reader._file
        infile.seek(self._position)

        with meta_charset(reader.charset):
            delta = read_variable_int(infile)
            status_byte = read_byte(infile)

            if status_byte < 0x80:
                if self._last_status is None:
                    raise OSError('running status without last_status')
                peek_data = [status_byte]
                status_byte = self._last_status
            else:
                if status_byte != 0xff:
                    # Meta messages don't set running status.
                    self._last_status = status_byte
                peek_data = []

            if status_byte == 0xff:
                msg = read_meta_message(infile, delta)
            elif status_byte in [0xf0, 0xf7]:
                msg = read_sysex(infile, delta, reader.clip)
            else:
                msg = read_message(
                    infile, status_byte, peek_data, delta, reader.clip)

        position = infile.tell()
        if position > self._end:
            raise OSError('message extends past end of track')
        self._position = position
        return msg


class _MidiTrackReader:
    """A re-iterable, lazy view of a single track."""

    def __init__(self, reader, index, start, end):
        self._reader = reader
        self.index = index
        self._start = start
        self._end = end

    def __iter__(self):
        self._reader._ensure_open()
        return _TrackIterator(
            self._reader, self._start, self._end)

    def __repr__(self):
        return '{}(index={})'.format(
            self.__class__.__name__, self.index)


class _MergedIterator:
    """Merge lazy track iterators in stable playback order."""

    def __init__(self, reader):
        self._reader = reader
        self._iterators = [iter(track) for track in reader._tracks]
        self._heap = []
        self._last_tick = 0
        self._max_tick = 0
        self._tempo = DEFAULT_TEMPO
        self._end_sent = False

        for index, iterator in enumerate(self._iterators):
            self._push_next(index, iterator, 0)

    def __iter__(self):
        return self

    def _push_next(self, index, iterator, base_tick):
        self._reader._ensure_open()
        try:
            msg = next(iterator)
        except StopIteration:
            return
        heapq.heappush(
            self._heap, (base_tick + msg.time, index, msg))

    @staticmethod
    def _copy_message(msg, delta):
        if msg.is_meta:
            return msg.copy(time=delta)
        else:
            return msg.copy(skip_checks=True, time=delta)

    def __next__(self):
        self._reader._ensure_open()

        while self._heap:
            absolute_tick, index, msg = heapq.heappop(self._heap)
            self._max_tick = max(self._max_tick, absolute_tick)
            self._push_next(index, self._iterators[index], absolute_tick)

            if msg.type == 'end_of_track':
                continue

            delta_ticks = absolute_tick - self._last_tick
            self._last_tick = absolute_tick
            delta = self._seconds_for_ticks(delta_ticks)

            if msg.type == 'set_tempo':
                self._tempo = msg.tempo

            return self._copy_message(msg, delta)

        if not self._end_sent:
            self._end_sent = True
            delta_ticks = self._max_tick - self._last_tick
            return MetaMessage(
                'end_of_track',
                time=self._seconds_for_ticks(delta_ticks))

        raise StopIteration

    def _seconds_for_ticks(self, ticks):
        if ticks > 0:
            return tick2second(
                ticks, self._reader.ticks_per_beat, self._tempo)
        else:
            return 0


class MidiFileReader:
    """Read a Standard MIDI File on demand.

    The source can be a filename or a seekable binary file object. The
    reader indexes track boundaries when it is created, but messages are
    parsed only as they are requested.

    ``iter_track()`` yields messages whose ``time`` attributes are
    delta times in ticks. ``iter_merged()`` (and iteration over the
    reader itself) yields messages in playback order with ``time``
    attributes converted to seconds using the file's tempo changes.
    Type 2 files can only be read track by track.

    Every iterator has its own cursor, so iterators for the same track,
    different tracks, or readers sharing the same stream can be
    interleaved safely. A closed reader closes files it opened itself,
    but never closes a file object supplied by the caller.
    """

    def __init__(self, filename=None, file=None, charset='latin1',
                 clip=False):
        if (file is None and filename is not None
                and hasattr(filename, 'read') and hasattr(filename, 'seek')):
            file = filename
            filename = None

        if filename is None and file is None:
            raise ValueError('requires filename or file')

        self.filename = filename
        self.charset = charset
        self.clip = clip

        self._closed = False
        self._owns_file = file is None
        self._file = None
        self._tracks = ()
        self._num_tracks = 0
        self.type = None
        self.ticks_per_beat = None

        if self._owns_file:
            self._file = open(filename, 'rb')
        else:
            self._file = file

        try:
            try:
                self._load_header()
            except (EOFError, OSError, ValueError):
                if self._owns_file:
                    raise
                # A caller may reuse one stream for several readers. Earlier
                # readers leave the stream at EOF, so retry from its start.
                self._file.seek(0)
                self._tracks = ()
                self._load_header()
        except Exception:
            self.close()
            raise

    def _load_header(self):
        infile = self._file
        with meta_charset(self.charset):
            (self.type, num_tracks,
             self.ticks_per_beat) = read_file_header(infile)

        if self.type not in range(3):
            raise ValueError(
                f'invalid format {self.type} (must be 0, 1 or 2)')

        tracks = []
        for index in range(num_tracks):
            name, size = read_chunk_header(infile)
            if name != b'MTrk':
                raise OSError('no MTrk header at start of track')

            start = infile.tell()
            end = start + size
            tracks.append(_MidiTrackReader(self, index, start, end))
            infile.seek(end)

        self._tracks = tuple(tracks)
        self._num_tracks = len(tracks)

    @property
    def file(self):
        """The underlying stream, or ``None`` after ``close()``."""
        return self._file

    @property
    def closed(self):
        """True if the reader has been closed."""
        return self._closed

    @property
    def num_tracks(self):
        """Number of tracks in the file."""
        return self._num_tracks

    @property
    def track_count(self):
        """Number of tracks in the file."""
        return self.num_tracks

    @property
    def format(self):
        """MIDI file type (0, 1 or 2)."""
        return self.type

    @property
    def tracks(self):
        """Lazy, re-iterable views of the file's tracks."""
        return list(self._tracks)

    def _ensure_open(self):
        if self._closed or self._file is None:
            raise ValueError('I/O operation on closed MidiFileReader')

    def track(self, index):
        """Return a lazy view of track ``index``."""
        self._ensure_open()
        return self._tracks[index]

    def iter_track(self, index):
        """Iterate over one track with delta times in ticks."""
        return iter(self.track(index))

    def read_track(self, index):
        """Alias for :meth:`iter_track`."""
        return self.iter_track(index)

    def iter_tracks(self):
        """Iterate over lazy track views in file order."""
        self._ensure_open()
        return (iter(track) for track in self._tracks)

    def iter_merged(self):
        """Iterate over all tracks in playback order.

        Message times are seconds relative to the previous message and
        account for ``set_tempo`` messages. Events with the same
        absolute time keep their original track/event order.
        """
        self._ensure_open()
        if self.type == 2:
            raise TypeError(
                "can't merge tracks in type 2 (asynchronous) file")
        return _MergedIterator(self)

    def merged(self):
        """Alias for :meth:`iter_merged`."""
        return self.iter_merged()

    def read_merged(self):
        """Alias for :meth:`iter_merged`."""
        return self.iter_merged()

    def iter_messages(self):
        """Alias for :meth:`iter_merged`."""
        return self.iter_merged()

    def __iter__(self):
        return self.iter_merged()

    def close(self):
        """Close the reader and any file it opened itself.

        A stream passed through the ``file`` argument is left open.
        """
        if self._closed:
            return

        self._closed = True
        file = self._file
        self._file = None
        self._tracks = ()
        if self._owns_file and file is not None:
            file.close()

    def __enter__(self):
        return self

    def __exit__(self, type, value, traceback):
        self.close()
        return False

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
