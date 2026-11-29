#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Mido contributors
#
# SPDX-License-Identifier: MIT

"""Read a MIDI file on demand instead of loading all messages."""

import argparse

from mido import MidiFileReader


def main():
    parser = argparse.ArgumentParser(
        description='Read the first events of a MIDI file lazily.')
    parser.add_argument('filename')
    parser.add_argument(
        '-n', '--count', type=int, default=20,
        help='number of merged events to print (default: 20)')
    args = parser.parse_args()

    with MidiFileReader(args.filename) as reader:
        print('type={} tracks={} ticks_per_beat={}'.format(
            reader.type, reader.num_tracks, reader.ticks_per_beat))

        for track_index, track in enumerate(reader.tracks):
            first = next(iter(track), None)
            if first is not None:
                print('track {} first event: {!r}'.format(
                    track_index, first))

        if reader.type == 2:
            print('Type 2 tracks are asynchronous and cannot be merged.')
            return

        print('first merged events:')
        for index, msg in enumerate(reader.iter_merged()):
            if index >= args.count:
                break
            print('  {:.6f}s {!r}'.format(msg.time, msg))


if __name__ == '__main__':
    main()
