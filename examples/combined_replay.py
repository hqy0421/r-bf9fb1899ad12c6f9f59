"""Drive the combined-quote (合引) workflow through a running HearingProof.

The bundled recording contains two usable resident segments on the public
channel: the continuation produced by splitting the deliberate overlap
observation (4500-6200 ms) and the later "map is exhibit seven" line
(7300-10500 ms). The 6200-7300 ms interval between them is not resident
speech and must be skipped by combined playback and excluded from the
spoken duration.

Run the service first against an empty database, then::

    python3 -m examples.combined_replay
"""
import argparse
import io
import json
import wave
from urllib.request import Request, urlopen


ISSUER = {"actor": "Combined quote demo",
          "reason": "Resident was interrupted and finished the sentence later; join the two checked segments"}


def post(url, path, body):
    request = Request(url.rstrip("/") + path, json.dumps(body).encode(),
                      {"Content-Type": "application/json"})
    with urlopen(request, timeout=5) as response:
        return json.load(response)


def get_bytes(url, path):
    with urlopen(url.rstrip("/") + path, timeout=5) as response:
        return response.read()


def wav_frames(payload):
    with wave.open(io.BytesIO(payload), "rb") as audio:
        return audio.getnframes(), audio.getframerate()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8745")
    args = parser.parse_args()
    url = args.url

    post(url, "/recognize", {})
    split = post(url, "/review/draft-2", {**ISSUER, "action": "split", "parts": [
        {"start_ms": 3800, "end_ms": 5400, "speaker": "witness", "channel": "floor",
         "text": "Open until dusk."},
        {"start_ms": 4500, "end_ms": 6200, "speaker": "resident", "channel": "public",
         "text": "No, until nine."},
    ]})
    resident_first = None
    for part in split["revisions"]:
        accepted = post(url, f"/review/{part['id']}", {**ISSUER, "action": "accept"})["revisions"][0]
        if accepted["speaker"] == "resident":
            resident_first = accepted
    if resident_first is None:
        raise SystemExit("Expected the split to produce a resident segment")
    resident_second = post(url, "/review/draft-3",
                           {**ISSUER, "action": "accept"})["revisions"][0]

    combined = post(url, "/quotes", {**ISSUER, "segments": [
        {"revision_id": resident_first["id"]},
        {"revision_id": resident_second["id"]},
    ]})
    print(f"Created {combined['id']} ({combined['kind']}): {combined['excerpt']}")

    plan = {"title": "Combined testimony demo", "sections": [
        {"title": "Interrupted resident sentence", "quote_ids": [combined["id"]]}]}
    preview = post(url, "/preview", plan)
    citation = preview["sections"][0]["citations"][0]
    anchor = citation["anchor"]
    print(f"Segments: {len(citation['segments'])} · each keeps its own observation basis: "
          f"{[s['basis']['observation_id'] for s in citation['segments']]}")
    print(f"Timing: spoken={anchor['duration_ms']}ms  outer span={anchor['span_ms']}ms  "
          f"interruption gap skipped={anchor['gap_ms']}ms")

    edition = post(url, "/editions", {**ISSUER, **plan,
                                      "expected_revision": preview["expected_revision"]})
    print(get_bytes(url, f"/editions/{edition['id']}.txt").decode("utf-8"))

    audio = get_bytes(url, f"/quotes/{combined['id']}/audio")
    frames, rate = wav_frames(audio)
    print(f"Combined playback WAV: {frames / rate:.3f}s ({frames} frames at {rate} Hz) "
          f"= {anchor['duration_ms']} ms of segment audio; the {anchor['gap_ms']} ms gap is absent")
    alias = get_bytes(url, f"/combined-audio?quote_id={combined['id']}")
    print(f"/combined-audio alias matches quote audio: {alias == audio}")


if __name__ == "__main__":
    main()
