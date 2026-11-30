#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 Ole Martin Bjorndalen <ombdalen@gmail.com>
#
# SPDX-License-Identifier: MIT

"""
Read a large MIDI file lazily with MidiStreamReader.

Unlike MidiFile, MidiStreamReader does not load every message into
memory. Track messages are parsed only when an iterator is advanced,
which makes it practical to browse very large files.

Usage:
    ./stream_midi_file.py song.mid
"""
import sys

from mido import MidiStreamReader


def main(filename):
    # Passing a path lets the reader open and close the file itself.
    with MidiStreamReader(filename) as reader:
        print(f'format {reader.type}, {len(reader.tracks)} track(s), '
              f'{reader.ticks_per_beat} ticks per beat')

        # Per-track iteration. The message time is the delta in ticks
        # since the previous message of the same track.
        for index, track in enumerate(reader.tracks):
            print(f'--- first events of track {index}')
            for message in reader.iter_track(track):
                print(f'  {message!r}')
                if message.type == 'note_on':
                    # Stop early: the reader can be traversed again
                    # from the beginning later.
                    break

        if reader.type == 2:
            print('type 2 tracks are asynchronous and cannot be merged')
            return

        # Merged playback-order iteration. Message times are deltas in
        # seconds with tempo changes applied, just like iterating over
        # a MidiFile.
        print('--- merged playback order')
        for message in reader.iter_merged():
            print(f'  {message.time:8.4f}s  {message!r}')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)
    main(sys.argv[1])
