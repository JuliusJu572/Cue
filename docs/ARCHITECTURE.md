# Architecture

```text
Browser / CLI
      |
Authenticated FastAPI API
      |
SQLite store + encrypted connections
      |
Single scheduler / durable task state machine
      |
Source adapters          Downloader adapter
AList / JSON / import    CD2 gRPC -> user's 115
      |
Public Douban watchlist -> baseline -> incremental watchlist -> search queue
```

The web app uses bundled vanilla HTML, CSS and JavaScript. It needs no frontend build server or external script CDN. CLI calls the same API and does not start a second worker.
The backend uses one worker and a POSIX lock for exclusive ownership of a data
directory. Do not start Uvicorn with multiple workers against one data directory.

Tasks are unique by `(info_hash, downloader_id)`. Claiming uses a SQLite immediate
transaction before any side effects. Submission ambiguity is retained rather than
retried. Remote completion and nonempty media file evidence are stored separately.
Initial Douban ingestion and baseline flag update share a transaction.

Connection configuration is Fernet-encrypted as one value. The 0600 master key
stays outside the repository. API read responses omit service tokens; validation
errors do not echo submitted payloads. Store file paths and media resource names
are local user data; do not include them in public bug reports without review.

## Extensions

Source adapter contract: `search(query) -> list[resource]`, `resolve(resource) -> magnet`.
Download adapter contract: `prepare(folder)`, `submit(magnet,folder)`,
`status(info_hash,folder)`, `media_files(folder)`, `close()`.

Keep private integrations outside the public source repository. Do not load
arbitrary remote Python code through configuration. New public adapters need
isolated protocol tests and explicit secret-redaction handling.

## Quark extension

The extension is independent of the 115 scheduler. `quark_routes.py` mounts a
loopback-only API. The browser receives short-lived local references in place
of credential-bearing upstream URLs. `quark_stream.py` reads ranges, retries
eligible partial transfers and relays approved HLS segments. Playback consumes
the authorized quality list and preserves the playhead when switching.

`quark_scan.py` walks a bounded set of directories. `quark_titles.py` and
`quark_creators.py` reconstruct local titles, seasons, episodes and editions.
`quark_cinema.py` publishes the catalog and carries matches and local edits
forward by file identity. `quark_metadata.py` and `quark_sources.py` resolve
titles and covers. `quark_tags.py` looks up sanitized public IDs in batches.
`quark_collections.py` builds ordered collections. The client in
`static/quark-deck.js` mixes standalone films and series on the original
Cover Flow stage. `static/shelves.js` provides season and episode navigation.

`quark_channel.py` indexes public Telegram messages in encrypted blocks.
A page and its history cursor share a transaction. The source manager can
pause and resume, maintain optional candidates and search cached posts.
Only a user-selected preview resolves a share. A separate single-use
confirmation submits the chosen files. `quark_targets.py` is the one-off
handoff for the Quark desktop application and a configured qBittorrent.

The optional command line journal tool in `quark_organize.py` is separate
from scanning and playback. Website navigation cannot invoke a move or
restore. Local snapshots, keys, caches, channel addresses and movement
records have no place in a distributed archive.

Run `pytest -q`, `ruff check cinebridge tests scripts/start_quark.py` and
`node --test tests/quark-ui.test.cjs` for local checks. The browser tests
use synthetic data and require no cloud account.
