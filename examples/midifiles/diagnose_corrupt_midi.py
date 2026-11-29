#!/usr/bin/env python3

# SPDX-FileCopyrightText: 2026 Mido contributors
#
# SPDX-License-Identifier: MIT

"""Report the precise location of malformed data in a MIDI file."""

import argparse

from mido import MidiFile, MidiFileError


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument('midifile')
    return parser.parse_args()


args = parse_args()

try:
    MidiFile(args.midifile)
except MidiFileError as error:
    print(f'track: {error.track_number}')
    print(f'track byte offset: {error.track_position}')
    print(f'file byte offset: {error.file_position}')
    print(f'position points to: {error.points_to}')
    print(f'reason: {error.reason}')
    print(f'error: {error.message}')
    raise SystemExit(1)
