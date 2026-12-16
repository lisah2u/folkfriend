"""Convert ABC notation into FolkFriend's queryable contour strings.

This is a faithful port of the pipeline the original FolkFriend index was
built with (``utils/folkfriend/data/midi.py`` and
``scripts/index-builder/build_non_user_data.py``, removed from the repo in
commit d64ed25). The search engine compares contours decoded from audio
against these strings, so they must be produced exactly the same way:

    ABC --abc2midi--> MIDI --py_midicsv--> note events
        --quantise every note to whole quavers at 125 bpm-->
        pitch letters ('a' = MIDI 48 ... 'V' = MIDI 95)

Requires the ``abc2midi`` binary (``brew install abcmidi`` on a Mac,
``apt-get install abcmidi`` on Debian) and ``pip install py_midicsv``.
"""

import math
import os
import string
import subprocess
import tempfile
from dataclasses import dataclass

import py_midicsv

MIDI_LOW = 48
MIDI_HIGH = 95
MIDI_NUM = MIDI_HIGH - MIDI_LOW + 1
MIDI_MAP = string.ascii_letters[:MIDI_NUM]

# abc2midi's hard-coded default: a quaver lasts 240 ticks at 125 bpm.
_DEFAULT_TEMPO = 125
_QUAVER_TICKS = 240


@dataclass
class Note:
    start: float
    end: float
    pitch: int

    @property
    def duration(self):
        return self.end - self.start

    def rel_pitch(self):
        # Fold notes outside the playable range back into it by octaves.
        pitch = self.pitch
        while pitch <= MIDI_LOW:
            pitch += 12
        while pitch >= MIDI_HIGH:
            pitch -= 12
        return pitch - MIDI_LOW


def build_abc(meter, mode, body):
    """Assemble the minimal ABC document the original builder fed abc2midi."""
    lines = ['X:1', 'T:', f'M:{meter.strip()}', 'L:1/8', f'K:{mode.strip()}']
    lines += body.replace('\\', '').replace('\r', '').split('\n')
    return '\n'.join(lines)


def abc_to_midi_csv(abc):
    """Run abc2midi on ``abc`` and return the MIDI as CSV lines.

    Returns ``(csv_lines, stderr)``. ``csv_lines`` is empty when abc2midi
    produced no file (unparseable ABC).
    """
    with tempfile.TemporaryDirectory() as tmp:
        midi_path = os.path.join(tmp, 'tune.mid')
        proc = subprocess.run(
            ['abc2midi', '-', '-quiet', '-silent', '-NGUI', '-o', midi_path],
            input=abc.encode('utf-8'), capture_output=True, timeout=30)
        stderr = proc.stderr.decode('utf-8', errors='replace')
        if not os.path.exists(midi_path):
            return [], stderr
        lines = py_midicsv.midi_to_csv(midi_path)
    return [line.strip().replace(', ', ',') for line in lines], stderr


def csv_to_notes(csv_lines):
    """Pair Note_on/Note_off events into notes, in the order they end."""
    active = {}
    notes = []
    for line in csv_lines:
        fields = line.split(',')
        if len(fields) < 5 or not fields[4].isdigit():
            continue
        _track, time, kind, _channel, pitch = fields[:5]
        pitch, time = int(pitch), int(time)
        if kind == 'Note_on_c':
            active.setdefault(pitch, time)
        elif kind == 'Note_off_c' and pitch in active:
            notes.append(Note(active.pop(pitch), time, pitch))
    return notes


def notes_to_contour(notes):
    """Quantise notes into a string of quavers, one letter per quaver.

    Kept deliberately identical to the original, including its rounding
    quirks, so new contours are comparable with the decoder's output.
    """
    quaver = float(_QUAVER_TICKS)  # tempo scale factor is 1.0 at 125 bpm
    contour = []
    music_time = 0.0
    output_time = 0.0
    for note in notes:
        music_time += note.duration
        if music_time <= output_time:
            continue
        rel = note.duration / quaver
        if rel.is_integer():
            output_time += note.duration
            contour.extend([note.rel_pitch()] * int(rel))
        elif rel < 1.0:
            output_time += quaver
            contour.append(note.rel_pitch())
        else:
            rounder = math.ceil if music_time > output_time else math.floor
            n = rounder(rel)
            output_time += n * quaver
            contour.extend([note.rel_pitch()] * n)
    return ''.join(MIDI_MAP[p] for p in contour)


def abc_to_contour(meter, mode, body):
    """Return ``(contour, stderr)`` for one setting. Contour may be ''."""
    csv_lines, stderr = abc_to_midi_csv(build_abc(meter, mode, body))
    return notes_to_contour(csv_to_notes(csv_lines)), stderr
