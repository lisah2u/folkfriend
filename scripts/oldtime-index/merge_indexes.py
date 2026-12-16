"""Merge several FolkFriend indexes into one.

Each input's tune and setting IDs are shifted into their own numeric range
(input 2 starts at 1,000,000, input 3 at 2,000,000, ...) so they cannot
collide. IDs stay strings of integers, as the Rust library expects.
Per-tune metadata (``tunes``) is carried over, with a ``source`` label.

Usage::

    python merge_indexes.py out_dir/ thesession=a.json tunearch=b.json
"""

import argparse
import json
import os
import time

OFFSET = 1_000_000


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('out_dir')
    parser.add_argument('inputs', nargs='+', help='label=path/to/folkfriend-non-user-data.json')
    args = parser.parse_args()

    merged = {'settings': {}, 'aliases': {}, 'tunes': {}}
    for n, spec in enumerate(args.inputs):
        label, path = spec.split('=', 1)
        with open(path) as f:
            index = json.load(f)
        shift = lambda i: str(int(i) + n * OFFSET)
        for sid, setting in index['settings'].items():
            merged['settings'][shift(sid)] = {**setting, 'tune_id': shift(setting['tune_id'])}
        for tid, names in index['aliases'].items():
            merged['aliases'][shift(tid)] = names
            meta = index.get('tunes', {}).get(tid, {})
            merged['tunes'][shift(tid)] = {**meta, 'source': label}
        print(f'{label}: {len(index["aliases"])} tunes, {len(index["settings"])} settings')

    os.makedirs(args.out_dir, exist_ok=True)
    out_path = os.path.join(args.out_dir, 'folkfriend-non-user-data.json')
    with open(out_path, 'w') as f:
        json.dump(merged, f, ensure_ascii=False, separators=(',', ':'))
    size = os.path.getsize(out_path)
    with open(os.path.join(args.out_dir, 'nud-meta.json'), 'w') as f:
        json.dump({'v': int(time.time() // 86400), 'size': size}, f)
    print(f'merged: {len(merged["aliases"])} tunes, {len(merged["settings"])} settings, '
          f'{size / 1e6:.1f} MB -> {out_path}')


if __name__ == '__main__':
    main()
