import re
from copy import deepcopy

from ..storage.ledger import RuleError, allocate, require, text_field
from ..audio.recording import timecode
from ..review import editorial


MAX_COMBINED_SEGMENTS = 30
CJK_BOUNDARY = re.compile(r"[㐀-䶿一-鿿豈-﫿]")


def responsibility(body):
    return {"actor": text_field(body.get("actor"), "actor", 100),
            "reason": text_field(body.get("reason"), "reason", 400)}


def selectable(state, revision_id):
    row = editorial.active_revision(state, revision_id, ("accepted",))
    if editorial.open_disputes(state, row["id"]):
        raise RuleError("Open objection blocks this revision from publication", 409)
    return row


def offset_span(part, text, label):
    start = part.get("start", part.get("start_offset", 0))
    end = part.get("end", part.get("end_offset", len(text)))
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= len(text):
        raise RuleError(f"{label} needs a non-empty character range in the accepted text")
    excerpt = text[start:end]
    if not excerpt.strip():
        raise RuleError(f"{label} excerpt cannot be blank")
    return start, end, excerpt


def join_excerpts(excerpts, join="auto"):
    """Join fragment texts.

    ``"auto"`` uses a space between Latin fragments and no separator across
    CJK boundaries, matching how a split sentence is restored in the article.
    An explicit separator (including ``""``) is used verbatim.
    """
    if join is not None and join != "auto":
        return join.join(excerpts)
    merged = excerpts[0] if excerpts else ""
    for fragment in excerpts[1:]:
        if not merged:
            merged = fragment
            continue
        if not fragment:
            continue
        boundary = merged[-1] + fragment[0]
        separator = "" if merged[-1].isspace() or fragment[0].isspace() or CJK_BOUNDARY.search(boundary) else " "
        merged += separator + fragment
    return merged


def _raw_combined_segments(body):
    if "quote_ids" in body:
        identifiers = body.get("quote_ids")
        if not isinstance(identifiers, list) or not all(isinstance(item, str) for item in identifiers):
            raise RuleError("quote_ids must be a list of quote ids")
        return [{"quote_id": identifier} for identifier in identifiers]
    for key in ("segments", "parts", "revisions"):
        if key in body:
            value = body[key]
            if isinstance(value, list) and all(isinstance(item, dict) for item in value):
                return value
            if isinstance(value, list) and all(isinstance(item, str) for item in value):
                return [{"revision_id": item} for item in value]
            raise RuleError(f"{key} must be a list of segment objects or revision ids")
    if "revision_ids" in body:
        identifiers = body["revision_ids"]
        if not isinstance(identifiers, list) or not all(isinstance(item, str) for item in identifiers):
            raise RuleError("revision_ids must be a list of revision ids")
        return [{"revision_id": identifier} for identifier in identifiers]
    raise RuleError("A combined quote needs segments (or quote_ids)")


def _join_setting(body):
    join = body.get("join", body.get("separator", "auto"))
    if not isinstance(join, str) or len(join) > 16 or any(ord(char) < 32 for char in join):
        raise RuleError("The join separator must be at most sixteen plain characters")
    return join


def create_single_quote(state, body):
    row = selectable(state, body.get("revision_id"))
    start, end, excerpt = offset_span(body, row["text"], "Quote")
    entry = {"id": allocate(state, "quote"), "revision_id": row["id"], "start": start,
             "end": end, "excerpt": excerpt, **responsibility(body)}
    state["quotes"][entry["id"]] = entry
    return entry


def create_combined_quote(state, body):
    """Group two or more accepted segments of one interrupted utterance.

    The segments stay independent revisions with their own audio intervals and
    editorial evidence; the combined quote only records the ordered selection
    that the edition will cite and play as one skipped-gap sequence.
    """
    author = responsibility(body)
    join = _join_setting(body)
    raw_segments = _raw_combined_segments(body)
    if not 2 <= len(raw_segments) <= MAX_COMBINED_SEGMENTS:
        raise RuleError(f"Combine between two and {MAX_COMBINED_SEGMENTS} speech segments")
    specs = []
    for index, raw in enumerate(raw_segments, 1):
        if not isinstance(raw, dict):
            raise RuleError("Each combined segment must be an object")
        source_quote_id = raw.get("quote_id")
        if source_quote_id is not None:
            source_quote = require(state["quotes"], source_quote_id, "quote")
            if source_quote.get("kind") == "combined":
                raise RuleError("A combined quote cannot be joined into another combined quote", 422)
            revision = selectable(state, source_quote["revision_id"])
            start, end = source_quote["start"], source_quote["end"]
            excerpt = source_quote["excerpt"]
            inherited_quote_id = source_quote["id"]
        else:
            revision_id = raw.get("revision_id")
            if not isinstance(revision_id, str):
                raise RuleError(f"Segment {index} needs a revision_id or quote_id")
            revision = selectable(state, revision_id)
            start, end, excerpt = offset_span(raw, revision["text"], f"Segment {index}")
            inherited_quote_id = None
        specs.append({"revision": revision, "start": start, "end": end, "excerpt": excerpt,
                      "source_quote_id": inherited_quote_id})
    speakers = {spec["revision"]["speaker"] for spec in specs}
    if len(speakers) != 1:
        raise RuleError("A combined quotation must join segments from the same speaker")
    specs.sort(key=lambda spec: (spec["revision"]["start_ms"], spec["revision"]["end_ms"],
                                spec["revision"]["id"]))
    for left, right in zip(specs, specs[1:]):
        if left["revision"]["end_ms"] > right["revision"]["start_ms"]:
            raise RuleError("Combined segments must be disjoint in time; overlapping speech is not one interrupted utterance")
    entry = {
        "id": allocate(state, "quote"), "kind": "combined", **author, "join": join,
        "excerpt": join_excerpts([spec["excerpt"] for spec in specs], join),
        "segments": [{
            "revision_id": spec["revision"]["id"], "start": spec["start"], "end": spec["end"],
            "excerpt": spec["excerpt"],
            **({"source_quote_id": spec["source_quote_id"]} if spec["source_quote_id"] else {}),
        } for spec in specs],
    }
    state["quotes"][entry["id"]] = entry
    return {**entry, "parts": entry["segments"]}


def quote(state, body):
    combined_keys = ("segments", "parts", "revisions", "revision_ids", "quote_ids")
    if any(key in body for key in combined_keys):
        return create_combined_quote(state, body)
    return create_single_quote(state, body)


def decision_records(state, row):
    return [{"objection_id": item["id"], "action": item["decision"]["action"],
             "actor": item["decision"]["actor"], "reason": item["decision"]["reason"]}
            for item in state["disputes"].values() if item["decision"] and
            (item["revision_id"] == row["id"] or item["decision"]["replacement_id"] == row["id"])]


def anchor_evidence(source, row):
    return {"recording_sha256": source["recording_sha256"], "channel": row["channel"],
            "start_ms": row["start_ms"], "end_ms": row["end_ms"],
            "from": timecode(row["start_ms"]), "to": timecode(row["end_ms"]),
            "duration_ms": row["end_ms"] - row["start_ms"]}


def segment_evidence(state, spec, quote_row):
    row = selectable(state, spec["revision_id"])
    source = state["observations"][row["source_id"]]
    source_quote = state["quotes"].get(spec["source_quote_id"]) if spec.get("source_quote_id") else None
    return {
        "revision_id": row["id"],
        "source_quote_id": spec.get("source_quote_id"),
        "text": spec["excerpt"],
        "text_span": [spec["start"], spec["end"]],
        "speaker": {"id": row["speaker"], "label": state["speakers"][row["speaker"]]},
        "anchor": anchor_evidence(source, row),
        "basis": {
            "observation_id": source["id"], "recognizer": source["recognizer"],
            "editor": row["actor"], "editor_reason": row["reason"],
            "selector": source_quote["actor"] if source_quote else quote_row["actor"],
            "selection_reason": source_quote["reason"] if source_quote else quote_row["reason"],
            "decisions": decision_records(state, row),
        },
    }


def combined_evidence(state, quote_row):
    segments = [segment_evidence(state, spec, quote_row) for spec in quote_row["segments"]]
    ranges = [segment["anchor"] for segment in segments]
    first, last = ranges[0], ranges[-1]
    speech_ms = sum(anchor["duration_ms"] for anchor in ranges)
    span_ms = last["end_ms"] - first["start_ms"]
    gap_ms = span_ms - speech_ms
    channels = {anchor["channel"] for anchor in ranges}
    anchor = {
        "kind": "combined", "quote_id": quote_row["id"],
        "recording_sha256": first["recording_sha256"],
        "channel": first["channel"] if len(channels) == 1 else "multiple",
        "start_ms": first["start_ms"], "end_ms": last["end_ms"],
        "from": first["from"], "to": last["to"],
        # Speech time is the sum of the used segments; the interruption gaps
        # between them are never counted as the resident's speech.
        "duration_ms": speech_ms, "speech_ms": speech_ms,
        "span_ms": span_ms, "gap_ms": gap_ms,
        "ranges": ranges,
    }
    basis = {
        "kind": "combined",
        "observation_ids": [segment["basis"]["observation_id"] for segment in segments],
        "revision_ids": [segment["revision_id"] for segment in segments],
        "selector": quote_row["actor"], "selection_reason": quote_row["reason"],
        "segments": [segment["basis"] for segment in segments],
    }
    return {
        "quote_id": quote_row["id"], "kind": "combined", "text": quote_row["excerpt"],
        "join": quote_row.get("join", "auto"),
        "speaker": segments[0]["speaker"], "anchor": anchor,
        "segments": segments, "parts": segments, "anchors": ranges, "basis": basis,
    }


def quote_evidence(state, quote_id):
    quote_row = require(state["quotes"], quote_id, "quote")
    if quote_row.get("kind") == "combined":
        return combined_evidence(state, quote_row)
    row = selectable(state, quote_row["revision_id"])
    source = state["observations"][row["source_id"]]
    decisions = decision_records(state, row)
    return {
        "quote_id": quote_id, "revision_id": row["id"], "text": quote_row["excerpt"],
        "text_span": [quote_row["start"], quote_row["end"]],
        "speaker": {"id": row["speaker"], "label": state["speakers"][row["speaker"]]},
        "anchor": anchor_evidence(source, row),
        "basis": {"observation_id": source["id"], "recognizer": source["recognizer"],
                  "editor": row["actor"], "editor_reason": row["reason"],
                  "selector": quote_row["actor"], "selection_reason": quote_row["reason"],
                  "decisions": decisions},
    }


def quote_audio(state, quote_id, recording):
    """Build the playable WAV for a quote.

    Single quotes use their parent revision interval; combined quotes render
    the ordered segment intervals back-to-back, dropping every intervening
    interruption and gap.
    """
    quote_row = require(state["quotes"], quote_id, "quote")
    if quote_row.get("kind") == "combined":
        ranges = []
        for spec in quote_row["segments"]:
            revision = require(state["revisions"], spec["revision_id"], "revision")
            ranges.append({"start_ms": revision["start_ms"], "end_ms": revision["end_ms"],
                           "channel": revision["channel"]})
        return recording.join_clips(ranges)
    revision = require(state["revisions"], quote_row["revision_id"], "revision")
    return recording.clip(revision["start_ms"], revision["end_ms"], revision["channel"])


def preview(state, body):
    sections = body.get("sections")
    if not isinstance(sections, list) or not 1 <= len(sections) <= 30:
        raise RuleError("Choose between one and thirty publication sections")
    seen = set()
    entries = []
    for section in sections:
        if not isinstance(section, dict):
            raise RuleError("Supply a title and citation list for each section")
        title = text_field(section.get("title"), "section title", 200)
        ids = section.get("quote_ids")
        if not isinstance(ids, list) or not 1 <= len(ids) <= 100:
            raise RuleError("Choose between one and one hundred citations for each section")
        citations = []
        for ident in ids:
            item = quote_evidence(state, ident)
            if ident in seen:
                raise RuleError("A citation can be placed only once in an edition")
            seen.add(ident)
            citations.append(item)
        entries.append({"title": title, "citations": citations})
    return {"title": text_field(body.get("title"), "edition title", 200), "sections": entries}


def publish(state, revision, body):
    if "expected_revision" in body and (type(body["expected_revision"]) is not int
                                        or body["expected_revision"] != revision):
        raise RuleError("Hearing changed after preview; create a new preview", 409)
    result = preview(state, body)
    edition = {"id": allocate(state, "edition"), "hearing_id": state["hearing_id"],
               "source_revision": revision, **result, **responsibility(body)}
    state["editions"][edition["id"]] = deepcopy(edition)
    return edition


def combined_text_line(item):
    anchor = item["anchor"]
    ranges = "; ".join(f"{part['anchor']['from']}–{part['anchor']['to']} {part['anchor']['channel']}"
                       for part in item["segments"])
    return (f"{item['speaker']['label']} [joined {len(item['segments'])} segments · {ranges} · "
            f"{timecode(anchor['duration_ms'])} spoken, {timecode(anchor['gap_ms'])} interruption gap skipped]: "
            f"{item['text']}")


def edition_text(edition):
    lines = [edition["title"]]
    for section in edition["sections"]:
        lines.extend(("", section["title"]))
        for item in section["citations"]:
            if item.get("kind") == "combined":
                lines.append(combined_text_line(item))
                continue
            anchor = item["anchor"]
            speaker = item["speaker"]["label"]
            lines.append(f"{speaker} [{anchor['from']}–{anchor['to']}, {anchor['channel']}]: {item['text']}")
    return "\n".join(lines) + "\n"
