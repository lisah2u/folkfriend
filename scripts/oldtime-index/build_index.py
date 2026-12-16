"""Build a FolkFriend tune index (folkfriend-non-user-data.json) from ABC.

Input is a JSON list of tune records, one per Tune Archive page::

    {
      "tune_id": "1234",            # stable integer-like string
      "title": "Sally Goodin",
      "aliases": ["Sally Gooden"],  # optional
      "url": "https://tunearch.org/wiki/Annotation:Sally_Goodin",
      "genre": "Old-Time",          # optional metadata, kept but not searched
      "origin": "American",
      "rhythm": "Reel",
      "abc": "X:1\\nT:Sally Goodin\\nM:C|\\nL:1/8\\nK:A\\n..."  # one or more tunes
    }

Output has the shape the app and the Rust library read::

    {"settings": {setting_id: {tune_id, meter, mode, abc, dance, contour}},
     "aliases":  {tune_id: [names...]},
     "tunes":    {tune_id: {url, genre, origin}}}   # extra; ignored by Rust

Usage::

    python build_index.py tunes.json out_dir/ [--workers 8]

writes ``out_dir/folkfriend-non-user-data.json``, ``out_dir/nud-meta.json``
and ``out_dir/build-report.json`` (settings that produced no contour).
"""

import argparse
import collections
import json
import os
import re
import time
from concurrent.futures import ProcessPoolExecutor
from fractions import Fraction

from abc_contour import abc_to_contour

STOP_WORDS = {"a", "an", "the", "at", "by", "for", "in", "of", "on",
              "to", "up", "and", "as", "but", "or", "nor"}
NON_WORD_CHARS = re.compile('[^a-z ]')
FIELD = re.compile(r'^([A-Za-z]):\s*(.*)$')

MODE_NAMES = {
    '': 'major', 'maj': 'major', 'major': 'major', 'ion': 'major',
    'm': 'minor', 'min': 'minor', 'minor': 'minor', 'aeo': 'minor',
    'dor': 'dorian', 'mix': 'mixolydian', 'lyd': 'lydian',
    'phr': 'phrygian', 'loc': 'locrian',
}
KEY = re.compile(r'^([A-G][#b]?)\s*([A-Za-z]*)')


# ---------------------------------------------------------------- ABC parsing

def split_abc_tunes(abc_text):
    """Split an ABC string into one block per tune.

    A new tune starts at each ``X:`` line, or at a ``T:`` line that follows a
    blank line (the Tune Archive often omits ``X:``).
    """
    blocks, current, after_blank = [], [], True
    for raw in abc_text.replace('\r', '').split('\n'):
        line = raw.rstrip()
        starts_tune = line.startswith('X:') or (line.startswith('T:') and after_blank)
        if starts_tune and any(l.startswith('K:') for l in current):
            blocks.append(current)
            current = []
        if line or current:
            current.append(line)
        after_blank = not line.strip() or line.lstrip().startswith('%')
    if current:
        blocks.append(current)
    return ['\n'.join(b).strip() for b in blocks if any(l.startswith('K:') for l in b)]


def normalise_mode(key_field):
    """'Ador' -> 'Adorian', 'G' -> 'Gmajor'. Unrecognised keys pass through."""
    match = KEY.match(key_field.strip())
    if not match:
        return key_field.strip()
    tonic, mode = match.groups()
    name = MODE_NAMES.get(mode.lower()[:3] if len(mode) > 1 else mode.lower())
    if name is None and mode.lower() in MODE_NAMES:
        name = MODE_NAMES[mode.lower()]
    return tonic + name if name else key_field.strip()


def default_unit_length(meter):
    """ABC standard: unit note 1/16 if the meter is below 3/4, else 1/8."""
    meter = meter.strip()
    if meter in ('C', 'C|', 'none', ''):
        return '1/8'
    try:
        return '1/16' if Fraction(meter) < Fraction(3, 4) else '1/8'
    except (ValueError, ZeroDivisionError):
        return '1/8'


def parse_setting(block):
    """Split one ABC tune into header fields and a body.

    The app renders ``K:`` and ``M:`` itself and then appends ``abc``, so the
    body must not repeat them. The unit length is made explicit in the body
    because the contour builder otherwise assumes ``L:1/8``.
    """
    header, body, in_body = {}, [], False
    for line in block.split('\n'):
        match = FIELD.match(line)
        if not in_body and match:
            key, value = match.groups()
            if key == 'K':
                in_body = True
            header.setdefault(key, value.strip())
            continue
        if in_body or not line.startswith('%'):
            in_body = in_body or bool(line.strip())
            body.append(line)
    if 'K' not in header:
        return None
    meter = header.get('M', '4/4') or '4/4'
    unit = header.get('L') or default_unit_length(meter)
    body_text = '\n'.join(l for l in body if not l.startswith('%')).strip()
    return {
        'title': header.get('T', ''),
        'meter': meter,
        'mode': normalise_mode(header['K']),
        'dance': header.get('R', '').strip().lower(),
        'abc': f'L:{unit}\n{body_text}',
    }


# -------------------------------------------------------------------- aliases
# Same de-duplication as the original thesession-based builder.

def clean_alias(alias):
    words = NON_WORD_CHARS.sub('', alias.lower()).split()
    words = (w for w in words if w not in STOP_WORDS)
    words = (w[:-1] if w.endswith('s') else w for w in words)
    words = ('favourite' if w == 'favorite' else w for w in words)
    return frozenset(words)


def deduplicate_aliases(aliases):
    seen, kept = set(), []
    for alias in aliases:
        cleaned = clean_alias(alias)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            kept.append((cleaned, alias))
    kept.sort(key=lambda c: len(c[0]))
    no_subsets = [alias for i, (cleaned, alias) in enumerate(kept)
                  if not any(cleaned < c for c, _ in kept[i:])]
    return sorted(no_subsets)


def strip_disambiguation(title):
    """'Sally Goodin (1) [2]' -> 'sally goodin'."""
    title = re.sub(r'\s*[\[(]\d+[\])]', '', title)
    # Tune Archive style "Barley Mow, The"
    title = re.sub(r'^(.*), (The|A|An)$', r'\2 \1', title.strip())
    return title.strip().lower()


# ---------------------------------------------------------------------- build

def _contour_job(args):
    setting_id, setting = args
    contour, stderr = abc_to_contour(setting['meter'], setting['mode'], setting['abc'])
    return setting_id, contour, stderr


def build(records, workers):
    settings, aliases, tunes = {}, collections.defaultdict(list), {}
    next_setting = 1
    for record in records:
        tune_id = str(record['tune_id'])
        blocks = split_abc_tunes(record.get('abc', ''))
        parsed = [p for p in map(parse_setting, blocks) if p]
        if not parsed:
            continue
        names = [record.get('title', '')] + record.get('aliases', [])
        names += [p['title'] for p in parsed]
        aliases[tune_id].extend(strip_disambiguation(n) for n in names if n)
        tunes[tune_id] = {k: record.get(k, '') for k in ('url', 'genre', 'origin')}
        for p in parsed:
            settings[str(next_setting)] = {
                'tune_id': tune_id,
                'meter': p['meter'],
                'mode': p['mode'],
                'abc': p['abc'],
                'dance': p['dance'] or record.get('rhythm', '').strip().lower(),
                'contour': '',
            }
            next_setting += 1

    failures = []
    with ProcessPoolExecutor(workers) as pool:
        for setting_id, contour, stderr in pool.map(
                _contour_job, settings.items(), chunksize=32):
            settings[setting_id]['contour'] = contour
            if not contour:
                failures.append({'setting_id': setting_id,
                                 'tune_id': settings[setting_id]['tune_id'],
                                 'abc2midi': stderr[-500:]})

    aliases = {tid: deduplicate_aliases(names) for tid, names in aliases.items()}
    return {'settings': settings, 'aliases': aliases, 'tunes': tunes}, failures


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('tunes_json')
    parser.add_argument('out_dir')
    parser.add_argument('--workers', type=int, default=os.cpu_count())
    args = parser.parse_args()

    with open(args.tunes_json) as f:
        records = json.load(f)
    start = time.time()
    index, failures = build(records, args.workers)

    os.makedirs(args.out_dir, exist_ok=True)
    out_path = os.path.join(args.out_dir, 'folkfriend-non-user-data.json')
    with open(out_path, 'w') as f:
        json.dump(index, f, ensure_ascii=False, separators=(',', ':'))
    size = os.path.getsize(out_path)
    # "v" is in days, like the original index's version number.
    with open(os.path.join(args.out_dir, 'nud-meta.json'), 'w') as f:
        json.dump({'v': int(time.time() // 86400), 'size': size}, f)
    with open(os.path.join(args.out_dir, 'build-report.json'), 'w') as f:
        json.dump({'tunes': len(index['aliases']),
                   'settings': len(index['settings']),
                   'no_contour': failures}, f, indent=1)

    print(f"{len(index['aliases'])} tunes, {len(index['settings'])} settings, "
          f"{len(failures)} without contour, {size / 1e6:.1f} MB, "
          f"{time.time() - start:.0f}s -> {out_path}")


if __name__ == '__main__':
    main()
