"""Read quote eligibility and compare the evidence contained in saved editions."""

from collections import Counter
from dataclasses import dataclass

from ..storage.ledger import require
from ..review.editorial import is_active, open_disputes


def quote_status(state, revision_ids):
    active_rows = [state["revisions"][ident] for ident in revision_ids if ident in state["revisions"]]
    if any(not is_active(state, row) for row in active_rows):
        return "Historical revision"
    if any(open_disputes(state, row["id"]) for row in active_rows):
        return "Open objection"
    return "Available"


def quote_objections(state, revision_ids):
    return [item["id"] for ident in revision_ids
            for item in open_disputes(state, ident)]


def quotes(state):
    result = []
    for selection in state["quotes"].values():
        if selection.get("kind") == "combined":
            segments = []
            speaker_ids = []
            channels = []
            speech_ms = 0
            for spec in selection["segments"]:
                row = state["revisions"][spec["revision_id"]]
                speaker_ids.append(row["speaker"])
                channels.append(row["channel"])
                speech_ms += row["end_ms"] - row["start_ms"]
                segments.append({
                    "revision_id": row["id"], "excerpt": spec["excerpt"],
                    "start_ms": row["start_ms"], "end_ms": row["end_ms"],
                    "channel": row["channel"], "speaker": state["speakers"][row["speaker"]],
                })
            ordered = sorted(segments, key=lambda item: (item["start_ms"], item["end_ms"]))
            span_ms = ordered[-1]["end_ms"] - ordered[0]["start_ms"]
            speaker_id = speaker_ids[0] if len(set(speaker_ids)) == 1 else None
            result.append({
                **selection,
                "kind": "combined",
                "status": quote_status(state, [spec["revision_id"] for spec in selection["segments"]]),
                "speaker": state["speakers"][speaker_id] if speaker_id else "Multiple speakers",
                "channel": channels[0] if len(set(channels)) == 1 else "multiple",
                "start_ms": ordered[0]["start_ms"], "end_ms": ordered[-1]["end_ms"],
                "duration_ms": speech_ms, "span_ms": span_ms, "gap_ms": span_ms - speech_ms,
                "segment_count": len(segments), "segments": ordered,
                "objections": quote_objections(state, [spec["revision_id"] for spec in selection["segments"]]),
            })
            continue
        row = state["revisions"][selection["revision_id"]]
        disputes = open_disputes(state, row["id"])
        status = "Historical revision" if not is_active(state, row) else "Open objection" if disputes else "Available"
        result.append({
            **selection, "status": status, "speaker": state["speakers"][row["speaker"]], "channel": row["channel"],
            "start_ms": row["start_ms"], "end_ms": row["end_ms"], "objections": [item["id"] for item in disputes],
        })
    return sorted(result, key=lambda row: (row["start_ms"], row["id"]))


def edition_stats(edition):
    sections = edition["sections"]
    entries = [entry for section in sections for entry in section["citations"]]
    return {
        "id": edition["id"], "title": edition["title"], "actor": edition["actor"], "reason": edition["reason"],
        "sections": len(sections), "quotes": len(entries),
        "speakers": dict(Counter(entry["speaker"]["label"] for entry in entries)),
        "channels": dict(Counter(entry["anchor"]["channel"] for entry in entries)),
    }


@dataclass(frozen=True)
class Place:
    section: int
    ordinal: int
    heading: str
    record: dict

    def report(self):
        return {"section": self.section, "ordinal": self.ordinal, "heading": self.heading,
                "text": self.record["text"], "speaker": self.record["speaker"], "anchor": self.record["anchor"]}


def positions(edition):
    return {item["quote_id"]: Place(section_number, ordinal, section["title"], item)
            for section_number, section in enumerate(edition["sections"], 1)
            for ordinal, item in enumerate(section["citations"], 1)}


def compare_editions(state, previous, current):
    before = require(state["editions"], previous, "previous edition")
    after = require(state["editions"], current, "current edition")
    left, right = positions(before), positions(after)
    result = []
    for ident in left.keys() | right.keys():
        origin, destination = left.get(ident), right.get(ident)
        if origin == destination:
            continue
        if origin is None:
            change = "Added"
        elif destination is None:
            change = "Removed"
        elif origin.record != destination.record:
            change = "Evidence changed"
        else:
            change = "Moved"
        result.append({"quote_id": ident, "change": change, "before": origin.report() if origin else None,
                       "after": destination.report() if destination else None})
    result.sort(key=lambda item: ((item["after"] or item["before"])["section"],
                                  (item["after"] or item["before"])["ordinal"], item["quote_id"]))
    return {"previous": edition_stats(before), "current": edition_stats(after), "changes": result}
