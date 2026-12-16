"""Turn a plain ABC file into the tune-record JSON that build_index.py reads.

Made for the April 2017 Tune Archive dump (``tunearch-corpus/all-abcs.txt``),
which has no page IDs, URLs or genre fields. Tunes are grouped by their
first ``T:`` line ("Sally Goodin [2]" stays distinct from "Sally Goodin",
as on the Archive), extra ``T:`` lines become aliases, and exact duplicate
transcriptions (the 2017 scraper fetched some tunes several times) are
dropped.

Usage::

    python records_from_abc_file.py all-abcs.txt tunes.json
"""

import argparse
import hashlib
import json
import re

from build_index import split_abc_tunes

NOT_NOTES = re.compile(r'\s+')


def fingerprint(block):
    """Hash of the music only, so header or spacing changes still match."""
    body = [l for l in block.split('\n') if not re.match(r'^[A-Za-z]:', l)]
    return hashlib.sha1(NOT_NOTES.sub('', ''.join(body)).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('abc_file')
    parser.add_argument('out_json')
    args = parser.parse_args()

    with open(args.abc_file, encoding='utf-8', errors='replace') as f:
        blocks = split_abc_tunes(f.read())

    tunes, seen = {}, set()
    for block in blocks:
        fp = fingerprint(block)
        if fp in seen:
            continue
        seen.add(fp)
        titles = [l[2:].strip() for l in block.split('\n') if l.startswith('T:')]
        title = titles[0] if titles else 'Untitled'
        rhythm = next((l[2:].strip() for l in block.split('\n')
                       if l.startswith('R:')), '')
        record = tunes.setdefault(title, {
            'tune_id': str(len(tunes) + 1), 'title': title, 'aliases': [],
            'url': '', 'genre': '', 'origin': '', 'rhythm': rhythm, 'abc': ''})
        record['aliases'] += [t for t in titles[1:] if t not in record['aliases']]
        record['abc'] += block + '\n\n'

    with open(args.out_json, 'w') as f:
        json.dump(list(tunes.values()), f, ensure_ascii=False)
    print(f'{len(blocks)} ABC blocks, {len(seen)} unique, '
          f'{len(tunes)} tunes -> {args.out_json}')


if __name__ == '__main__':
    main()
