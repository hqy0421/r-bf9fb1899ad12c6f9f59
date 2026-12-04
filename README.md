# HearingProof

HearingProof is a local HTTP workbench for preparing a transcript of the synthetic North Bank path hearing. Recognition proposes observations from a checked-in two-channel recording. An editor can inspect the audio, reject doubtful suggestions, split overlapping speakers, correct words and timing, and record the reason for each review. An edition cites only the selected accepted text and retains the evidence that supported publication.

## Run with Python 3.12

The service and tests use the standard library. No network dependency, model, or key is required. From this directory:

```sh
python3 -m hearingproof.service --db var/hearing.sqlite --port 8745
```

From another terminal, run this once against an empty database:

```sh
python3 -m examples.replay
```

The demo prints two quotes with different speakers and channels even though both came from the same merged recognition observation. You can listen to the entire synthesized recording at http://127.0.0.1:8745/recording.wav and to a single channel at http://127.0.0.1:8745/clip?start_ms=4500&end_ms=5400&channel=public.

```sh
python3 -m unittest discover -s tests -v
```

The interrupted-utterance demo drives the combined-quote workflow against a
running instance with an empty database:

```sh
python3 -m examples.combined_replay
```

## Browser workbench

Open http://127.0.0.1:8745/workbench on the same machine and enter an editor name. The
Review page loads the checked-in recognition suggestions and lets you listen, revise,
split and accept each line. Accepted lines can be selected as publication excerpts or
challenged through the objection tool. On the Editions page, two excerpts from one
speaker separated by an interruption can be combined into a single 合引 quote: the
combined player skips the middle interjection, and the preview keeps a separate basis
for every segment. Editions supports saved drafts, previews,
publication, and comparison of committed versions.

Use Listen for per-channel waveforms and levels, Notebook for listening points, and
Playlists to replay chosen audio ranges in order. Session plan manages the running
order and speaker directory. Queue maintains editorial work independently of transcript
acceptance. Glossary highlights spelling variants for listening, and the report tabs
show evidence history, coverage, activity, and printable review worksheets. The
worksheet CSV identifies the ledger revision used to build the report.

## HTTP workflow

| Method and path | Input and result |
| --- | --- |
| GET /recording | Recording hash, duration, sample rate, channel names |
| GET /recording.wav | The complete stereo WAV |
| GET /clip | Pass start_ms, end_ms and channel in the query. Returns a mono WAV for that interval. |
| POST /recognize | Send an empty object. Returns accepted-for-review draft IDs and withheld observation IDs. Repeated calls replay the stored outcome. |
| GET /review | Read the original model observations, the speaker roster and all human revision history. |
| POST /review/{revision_id} | Send an action of accept, reject or split. Always include actor and reason. Accept may correct text, speaker, channel, start_ms and end_ms; split requires those five fields for each object in parts. |
| POST /objections | Send revision_id of an active accepted revision, claim, actor and reason. |
| GET /objections | List objections and decisions. |
| POST /objections/{objection_id}/resolve | Send actor and reason with action dismiss or uphold. Uphold also needs a correction object with at least one changed editorial field. |
| POST /quotes | Send revision_id of an eligible accepted revision, actor, reason, and optionally start/end Unicode code-point offsets. Offsets describe a half-open interval in the accepted text. To combine segments of one interrupted utterance, send `segments` (or `parts`) as an ordered list of `{revision_id, start?, end?}` objects, or `quote_ids` of existing single quotes; `join` may set the separator (`auto` joins Latin fragments with a space and CJK boundaries without one). The response is a `kind: "combined"` quote with one stored segment selection per source. `POST /quotes/combined` and `POST /combined-quotes` are aliases. |
| GET /quotes | List stored quote records (the same rows as `/tools/quotes`, including combined summaries). |
| GET /quotes/{quote_id} | Return one stored quote record. |
| GET /quotes/{quote_id}/audio | Return a mono WAV of the quote's audio. A single quote renders its parent revision interval; a combined quote concatenates its segment intervals in order, so every interruption and gap between segments is skipped. `/clip?quote_id=...` and `GET /combined-audio?quote_id=...` render the same joined WAV. |
| POST /preview | Send title and sections, an ordered array of objects with title and ordered quote_ids. Returns composed quotes and expected_revision. A combined quote becomes one citation with `kind: "combined"`, a `segments` array (each with its own text span, speaker, anchor and basis), and a combined anchor whose `duration_ms` is the sum of segment lengths while `span_ms`/`gap_ms` also report the outer span and the excluded interruption time. |
| POST /editions | Send the same plan as preview with actor and reason. Pass expected_revision from the preview for an optimistic commit guard. |
| GET /editions | List committed editions. |
| GET /editions/{edition_id} | Return the committed JSON snapshot and its citation evidence. Suffix the ID with .txt for plain text. |

Times are nonnegative integer milliseconds with half-open endpoints. A quote can select a substring. Its audio timecode covers the parent accepted editorial segment. The recognition adapter does not supply word timestamps. When a model marks a draft as overlapping, the editor may split it across channels or reject it before creating any quote. Splits create pending parts, each with the original observation ID and its own interval, channel and speaker. Call accept for each part the editor confirms. Same-channel parts of a split may touch at their endpoints.

### Interrupted utterances and combined quotes (合引)

A resident can be cut off mid-sentence by the chair and finish after the interjection. Each usable piece stays its own accepted revision with its own interval, channel, speaker and review basis; the editor does not merge the revisions, because a publication must still be able to show exactly which evidence supports each piece. Once the two segments are accepted (and any ordinary per-segment excerpts are made), the Editions → “Combine an interrupted utterance” tool — or `POST /quotes` with `segments`/`quote_ids` — creates one combined quote.

The rules enforced by the service:

- A combined quote joins **two to thirty segments of the same speaker**, each an active accepted revision with no open objection. Segment intervals must be disjoint and are canonicalized in chronological order; overlapping same-speaker intervals are rejected as one utterance.
- Combined playback (`GET /quotes/{id}/audio`) copies only the selected segment ranges back-to-back. The host's interjection and every interval between the segments — even a gap of a few milliseconds — are never inserted or counted as resident speech. The combined anchor reports `duration_ms = Σ(end_ms − start_ms)` alongside the outer `span_ms` and the excluded `gap_ms`.
- A cross-segment citation in a preview or committed edition contains a `segments` array; every segment carries its own `text`/`text_span`, `speaker`, `anchor` and `basis` (observation id, recognizer, accepting editor and selection record, plus objection decisions). The edition snapshot and its `.txt` export retain all of it.
- Quoting only the continuation (a ordinary single quote on the second segment, optionally a substring) publishes exactly that one citation: its audio is only that segment and its evidence names only that revision and observation. The first segment's sound, timecode, observation and editorial responsibility are absent from the preview, the committed JSON snapshot and the plain-text edition. Combination is opt-in and never links segments automatically.

The browser workbench shows the joined citation with a “Play combined (skip interruption)” button plus separate Listen controls and basis disclosures for each segment; the quote library labels combined quotes with their spoken duration and skipped gap.

Recognition suggestions below 0.70 or without a roster speaker remain visible in raw evidence and produce no draft. An open objection blocks a quote from selection or fresh publication. An upheld objection retires the accepted revision and supplies a new one. Existing quotes continue to point to their selected historical revision and must be selected again for a new publication from its successor. Previously published editions retain their original content and supporting evidence.

The local adapter implements the Recognizer protocol in hearingproof/recognition.py. To swap it, construct Hearing with an adapter instance. The included adapter returns deterministic observations paired by hash to the bundled WAV, including a deliberate merge and a withheld hypothesis. The recording uses synthesized voices for fictional participants. The local service binds only to loopback and the editable API is intended for a trusted workstation.
