"""Measure how well a FolkFriend index recognises real recordings.

Takes a manifest of labelled recordings, cuts a few short query slices from
each (like a phone held up to a session for a few seconds), runs the
``folkfriend`` CLI against one or more indexes, and reports how often the
true tune is ranked first or in the top 10.

Manifest (CSV, header row)::

    path,title
    clips/tune-01.m4a,Red Prairie Dawn
    clips/tune-16.m4a,Three Thin Dimes|Walk Along John to Kansas

``title`` may list alternatives separated by ``|``; any one counts. Titles
are compared with the same normalisation the index uses for aliases
(case, punctuation, stop words, plurals).

Usage::

    python evaluate.py manifest.csv --index old=path/a.json --index new=path/b.json \\
        [--folkfriend ../../rust/target/release/folkfriend] [--slices 3] [--seconds 12] \\
        [--out results.csv]

Needs ffmpeg. A recording counts as found for an index if the tune is found
in any of its slices; per-slice rates are reported too.
"""

import argparse
import csv
import json
import os
import re
import subprocess
import tempfile
from collections import defaultdict

from build_index import clean_alias

HEADER = re.compile(r'^=== Query for file "(.*)" ===$')
ROW = re.compile(r'^"([^"]*)"\t"([^"]*)"\t([0-9.eE+-]+)$')


def duration(path):
    out = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                          '-of', 'csv=p=0', path], capture_output=True, text=True)
    return float(out.stdout.strip() or 0)


def cut_slices(path, out_dir, stem, n, seconds):
    """Evenly spaced slices from 15%..75% of the recording, skipping intros."""
    total = duration(path)
    if total <= 0:
        return []
    if total <= seconds:
        starts = [0.0]
    else:
        span = max(0.0, total * 0.75 - seconds)
        lo = min(total * 0.15, span)
        starts = [lo + (span - lo) * i / max(1, n - 1) for i in range(n)] if n > 1 else [lo]
    slices = []
    for i, start in enumerate(starts):
        name = f'{stem}-s{i}.wav'
        # bitexact + no metadata: the CLI's WAV reader rejects extra chunks
        subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-ss', f'{start:.2f}',
                        '-t', str(seconds), '-i', path, '-ac', '1', '-ar', '48000',
                        '-c:a', 'pcm_s16le', '-fflags', '+bitexact', '-map_metadata', '-1',
                        os.path.join(out_dir, name)], check=True)
        slices.append(name)
    return slices


def run_queries(folkfriend, index_path, slices_csv):
    """Run the CLI with ``index_path`` as its index; return {wav: [tune_ids]}."""
    with tempfile.TemporaryDirectory() as home:
        os.makedirs(os.path.join(home, '.folkfriend'))
        os.symlink(os.path.abspath(index_path),
                   os.path.join(home, '.folkfriend', 'folkfriend-non-user-data.json'))
        out = subprocess.run([folkfriend, 'query', slices_csv], capture_output=True,
                             text=True, env={**os.environ, 'HOME': home})
    results, current = defaultdict(list), None
    for line in out.stdout.splitlines():
        # CSV input gives one line per file: "slice.wav,id1,id2,..." (top 100)
        if line.endswith('.wav') or re.match(r'^[^,"]+\.wav,', line):
            name, *ids = line.split(',')
            results[os.path.basename(name)] = ids
        elif (m := HEADER.match(line)):
            current = os.path.basename(m.group(1))
        elif current and (m := ROW.match(line)):
            results[current].append(m.group(1))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('manifest')
    parser.add_argument('--index', action='append', required=True,
                        help='name=path/to/folkfriend-non-user-data.json (repeatable)')
    parser.add_argument('--folkfriend', default=os.path.join(
        os.path.dirname(__file__), '..', '..', 'rust', 'target', 'release', 'folkfriend'))
    parser.add_argument('--slices', type=int, default=3)
    parser.add_argument('--seconds', type=float, default=12)
    parser.add_argument('--out', help='per-recording results CSV')
    args = parser.parse_args()

    base = os.path.dirname(os.path.abspath(args.manifest))
    with open(args.manifest, newline='') as f:
        rows = [r for r in csv.DictReader(f) if r['title'].strip()]

    work = tempfile.mkdtemp(prefix='ff-eval-')
    slices_by_row = []
    for i, row in enumerate(rows):
        path = os.path.join(base, row['path'])
        slices_by_row.append(cut_slices(path, work, f'r{i:04d}', args.slices, args.seconds))
    slices_csv = os.path.join(work, 'slices.csv')
    with open(slices_csv, 'w') as f:
        f.writelines(s + '\n' for slices in slices_by_row for s in slices)

    per_row = [dict(row) for row in rows]
    print(f'{len(rows)} recordings, {sum(map(len, slices_by_row))} slices of '
          f'{args.seconds:.0f}s\n')
    print(f'{"index":10} {"in index":>9} {"top-1":>12} {"top-10":>12} '
          f'{"slice top-1":>12} {"slice top-10":>13}')

    for spec in args.index:
        name, path = spec.split('=', 1)
        with open(path) as f:
            aliases = json.load(f)['aliases']
        keys = {tid: {clean_alias(a) for a in names} for tid, names in aliases.items()}
        results = run_queries(args.folkfriend, path, slices_csv)

        n_in = top1 = top10 = s1 = s10 = n_slices = 0
        for row, slices, out in zip(rows, slices_by_row, per_row):
            wanted = {clean_alias(t) for t in row['title'].split('|') if t.strip()}
            true_ids = {tid for tid, k in keys.items() if k & wanted}
            ranks = []
            for s in slices:
                ids = results.get(s, [])
                rank = next((r for r, tid in enumerate(ids, 1) if tid in true_ids), None)
                ranks.append(rank)
                n_slices += 1
                s1 += rank == 1
                s10 += rank is not None and rank <= 10
            best = min((r for r in ranks if r), default=None)
            n_in += bool(true_ids)
            top1 += best == 1
            top10 += best is not None and best <= 10
            top_guess = results.get(slices[0], [None])[0] if slices else None
            out[f'{name}_in_index'] = bool(true_ids)
            out[f'{name}_best_rank'] = best or ''
            out[f'{name}_first_guess'] = aliases.get(top_guess, [''])[0] if top_guess else ''

        n = len(rows)
        pct = lambda a, b: f'{a}/{b} ({100 * a / b:.0f}%)' if b else '-'
        print(f'{name:10} {n_in:>4}/{n:<4} {pct(top1, n):>12} {pct(top10, n):>12} '
              f'{pct(s1, n_slices):>12} {pct(s10, n_slices):>13}')

    if args.out:
        with open(args.out, 'w', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=list(per_row[0].keys()))
            writer.writeheader()
            writer.writerows(per_row)
        print(f'\nPer-recording results: {args.out}')


if __name__ == '__main__':
    main()
