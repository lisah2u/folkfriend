# Old-time tune index

Scripts that replace FolkFriend's thesession.org (Irish) tune index with
tunes from the [Traditional Tune Archive](https://tunearch.org), which is
rich in American old-time repertoire.

```
crawl_tunearch.py ──> tunes.json ──> build_index.py ──> folkfriend-non-user-data.json
records_from_abc_file.py (2017 dump) ─┘
```

| Script | What it does |
| --- | --- |
| `crawl_tunearch.py` | Polite, resumable crawl of tunearch `/wiki/` tune pages (ABC + genre, region, rhythm, aliases). Respects robots.txt and its 5 s crawl delay; never touches the API. |
| `records_from_abc_file.py` | Converts a plain ABC file (e.g. the April 2017 `all-abcs.txt` dump) into the same tune-record JSON, minus metadata. |
| `build_index.py` | Builds the FolkFriend index: splits settings, normalises key/mode, computes contours, de-duplicates aliases. Tune-level metadata goes in an extra top-level `tunes` key that the Rust library ignores. |
| `abc_contour.py` | ABC → contour string, ported from the original (since deleted) index builder so contours match what the audio decoder emits. |

## Setup (Mac)

```bash
brew install abcmidi
pip install requests lxml py_midicsv
```

## Crawl

```bash
cd scripts/oldtime-index
python crawl_tunearch.py crawl --limit 5   # quick test
python crawl_tunearch.py status
python crawl_tunearch.py crawl             # full run, ~3.5 days; Ctrl-C to pause, rerun to resume
python crawl_tunearch.py export tunes.json
```

## Build and use the index

```bash
python build_index.py tunes.json out/
cp out/folkfriend-non-user-data.json ~/.folkfriend/   # used by the `folkfriend` CLI
```

## Checks done

* Contour port vs. the shipped index: 376/400 random thesession settings
  reproduce the stored contour exactly; the rest differ in repeat/ending and
  triplet handling between abc2midi versions (median similarity 0.84).
* 2017 dump → 21,777 tunes, 22,891 settings, 12 without a contour, 13 MB.
* Synthetic audio (timidity, 12 s, fiddle) of 7 old-time standards queried
  against that index: 6/7 ranked first.

The `folkfriend` CLI's WAV reader rejects some files (odd trailing byte).
Re-encode first: `ffmpeg -i in.wav -ac 1 -ar 48000 -c:a pcm_s16le -fflags +bitexact -map_metadata -1 out.wav`.

## Make the merged index the default

```bash
scripts/oldtime-index/make_default_index.sh   # uses ~/code/tunearch-corpus/all-abcs.txt
```

Builds the Tune Archive index, merges it with the original thesession index,
and installs the result in `app/public/res/` (the web app's default source)
and `~/.folkfriend/` (read by the `folkfriend` CLI).

## Run the web app on the new index

In this fork the app loads its index from `/res` (i.e. `app/public/res/`).
Set `VUE_APP_INDEX_BASE=https://folkfriend-app-data.web.app` for the original; a cached index
from a different source is replaced on the next load. Tune pages link
"Source" to the Tune Archive page when the index carries URLs.

```bash
# once: Rust -> WebAssembly for the app (needs wasm-pack: cargo install wasm-pack)
cd rust && wasm-pack build --target bundler --release --no-default-features \
  && mkdir -p ../app/src/wasm && cp pkg/* ../app/src/wasm/ && cd ..

# index files go in app/public/res/ (git-ignored)
mkdir -p app/public/res && cp scripts/oldtime-index/out/*.json app/public/res/

cd app && npm install
npm run serve        # dev server, http://localhost:8080
```

On Node 17+ you may need `NODE_OPTIONS=--openssl-legacy-provider`.
Checked: with the 2017 index the app loads it (about 0.3 s), name search
works and tune pages render sheet music.

## Evaluate on recordings

```bash
python evaluate.py manifest.csv \
  --index thesession=path/to/original.json --index tunearch=out/folkfriend-non-user-data.json
```

`manifest.csv` has `path,title` columns (alternatives separated by `|`).
Three 12-second slices are cut from each recording (15–75% of its length),
and a recording counts as found when any slice ranks the right tune.

`merge_indexes.py` combines indexes (e.g. thesession + Tune Archive) with
non-colliding IDs.

First results (Dec 2026, 2017 Tune Archive dump):

| Index | Clean recordings (80): top-1 / top-10 | Jam clips (36): top-1 / top-10 | Tunes present (clean / jam) |
| --- | --- | --- | --- |
| thesession (original) | 26% / 29% | 14% / 22% | 40 / 17 |
| Tune Archive 2017 | 18% / 20% | 11% / 22% | 42 / 15 |
| merged | 28% / 32% | 17% / 25% | 57 / 24 |
