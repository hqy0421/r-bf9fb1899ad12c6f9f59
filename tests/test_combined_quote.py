import io
import json
import math
import struct
import hashlib
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from hearingproof.service import Hearing, HearingServer
from hearingproof.audio.recording import Recording
from hearingproof.edition.publication import join_excerpts

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
AUTHOR = {"actor": "Combined quote editor", "reason": "The two segments are one interrupted resident sentence"}


class HttpCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.database = Path(self.temp.name) / "hearing.sqlite"
        self.hearing = Hearing(self.database, **self.hearing_kwargs())
        self.server = HearingServer(("127.0.0.1", 0), self.hearing)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.03})
        self.thread.start()
        self.addCleanup(self.stop_server)

    def hearing_kwargs(self):
        return {}

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)

    def request(self, path, body=None):
        request = Request(f"http://127.0.0.1:{self.server.server_port}{path}")
        if body is not None:
            request = Request(request.full_url, json.dumps(body).encode(),
                             {"Content-Type": "application/json"})
        try:
            response = urlopen(request, timeout=4)
        except HTTPError as error:
            response = error
        with response:
            value = response.read()
            if response.headers.get_content_type() == "application/json":
                value = json.loads(value)
            return response.code, value

    def post(self, path, body, expected=201):
        status, payload = self.request(path, body)
        self.assertEqual(status, expected, payload)
        return payload

    def recognize(self):
        return self.post("/recognize", {}, 200)

    def accept(self, ident, **fields):
        return self.post(f"/review/{ident}", {"action": "accept", **AUTHOR, **fields})["revisions"][0]

    def quotation(self, row, **fields):
        return self.post("/quotes", {"revision_id": row["id"], **AUTHOR, **fields})

    def plan(self, *quotes):
        return {"title": "Combined hearing minutes", "sections": [
            {"title": "Resident testimony", "quote_ids": [quote["id"] for quote in quotes]}]}

    def split_body(self):
        return {"action": "split", **AUTHOR, "parts": [
            {"start_ms": 3800, "end_ms": 5400, "channel": "floor", "speaker": "witness",
             "text": "Open until dusk."},
            {"start_ms": 4500, "end_ms": 6200, "channel": "public", "speaker": "resident",
             "text": "No, until nine."},
        ]}

    @staticmethod
    def pcm(wav_bytes):
        with wave.open(io.BytesIO(wav_bytes)) as audio:
            return audio.readframes(audio.getnframes())

    @staticmethod
    def wav_frames(wav_bytes):
        with wave.open(io.BytesIO(wav_bytes)) as audio:
            return audio.getnframes()


class CombinedQuoteBaselineTest(HttpCase):
    """The checked-in fixture already has two accepted resident segments."""

    def resident_segments(self):
        self.recognize()
        split = self.post("/review/draft-2", self.split_body())["revisions"]
        witness, resident_a = (self.accept(row["id"]) for row in split)
        resident_b = self.accept("draft-3")
        return witness, resident_a, resident_b

    def test_combined_quote_skips_gap_and_keeps_each_segment_basis(self):
        _witness, resident_a, resident_b = self.resident_segments()
        combo = self.post("/quotes", {"segments": [
            {"revision_id": resident_a["id"]},
            {"revision_id": resident_b["id"]}], **AUTHOR})
        self.assertEqual(combo["kind"], "combined")
        self.assertEqual(combo["excerpt"], "No, until nine. The map is exhibit seven.")
        self.assertEqual([segment["revision_id"] for segment in combo["segments"]],
                         [resident_a["id"], resident_b["id"]])

        preview = self.post("/preview", self.plan(combo), 200)
        citation = preview["sections"][0]["citations"][0]
        self.assertEqual(citation["kind"], "combined")
        self.assertEqual([segment["revision_id"] for segment in citation["segments"]],
                         [resident_a["id"], resident_b["id"]])
        first, second = citation["segments"]
        self.assertEqual((first["speaker"]["id"], first["anchor"]["channel"], first["anchor"]["from"]),
                         ("resident", "public", "00:00:04.500"))
        self.assertEqual((second["speaker"]["id"], second["anchor"]["channel"], second["anchor"]["to"]),
                         ("resident", "public", "00:00:10.500"))
        self.assertEqual({segment["basis"]["observation_id"] for segment in citation["segments"]},
                         {"obs-2", "obs-3"})
        self.assertEqual({segment["basis"]["editor"] for segment in citation["segments"]},
                         {AUTHOR["actor"]})
        # Speech time is the sum of the two segments; the 1100 ms between them
        # (which contains the other speaker's overlap exchange) is excluded.
        self.assertEqual(citation["anchor"]["duration_ms"], 4900)
        self.assertEqual(citation["anchor"]["speech_ms"], 4900)
        self.assertEqual(citation["anchor"]["span_ms"], 6000)
        self.assertEqual(citation["anchor"]["gap_ms"], 1100)

        status, combined_wav = self.request(f"/quotes/{combo['id']}/audio")
        self.assertEqual(status, 200)
        self.assertEqual(self.wav_frames(combined_wav), 4900 * 16)
        clip_a = self.request("/clip?start_ms=4500&end_ms=6200&channel=public")[1]
        clip_b = self.request("/clip?start_ms=7300&end_ms=10500&channel=public")[1]
        self.assertEqual(self.pcm(combined_wav), self.pcm(clip_a) + self.pcm(clip_b))
        # The query alias resolves the same skipped-gap rendering.
        self.assertEqual(self.request(f"/clip?quote_id={combo['id']}")[1], combined_wav)

        edition = self.post("/editions", {**self.plan(combo), **AUTHOR})
        text = self.request(f"/editions/{edition['id']}.txt")[1].decode("utf-8")
        for needle in ("00:00:04.500", "00:00:06.200", "00:00:07.300", "00:00:10.500",
                       "No, until nine.", "The map is exhibit seven.", "interruption gap skipped"):
            self.assertIn(needle, text)
        snapshot = self.request(f"/editions/{edition['id']}")[1]
        saved = snapshot["sections"][0]["citations"][0]
        self.assertEqual({segment["basis"]["observation_id"] for segment in saved["segments"]},
                         {"obs-2", "obs-3"})
        self.assertEqual(saved["anchor"]["gap_ms"], 1100)

    def test_quoting_only_the_continuation_excludes_first_segment(self):
        _witness, resident_a, resident_b = self.resident_segments()
        # Only the latter segment, and even a sub-passage of it, is published.
        suffix = self.quotation(resident_b, start=11, end=25)
        self.assertEqual(suffix["excerpt"], "exhibit seven.")
        edition = self.post("/editions", {**self.plan(suffix), **AUTHOR})
        snapshot = self.request(f"/editions/{edition['id']}")[1]
        citation = snapshot["sections"][0]["citations"][0]
        self.assertNotIn("kind", citation)
        self.assertEqual(citation["revision_id"], resident_b["id"])
        self.assertEqual(citation["basis"]["observation_id"], "obs-3")
        self.assertEqual(citation["anchor"]["start_ms"], 7300)
        published_json = json.dumps(snapshot, ensure_ascii=False)
        published_text = self.request(f"/editions/{edition['id']}.txt")[1].decode("utf-8")
        for forbidden in ("obs-2", "No, until nine", "00:00:04.500", resident_a["id"]):
            self.assertNotIn(forbidden, published_json)
            self.assertNotIn(forbidden, published_text)
        self.assertIn("exhibit seven.", published_text)
        self.assertIn("00:00:07.300", published_text)
        status, quote_wav = self.request(f"/quotes/{suffix['id']}/audio")
        self.assertEqual(status, 200)
        self.assertEqual(self.wav_frames(quote_wav), (10500 - 7300) * 16)
        clip_b = self.request("/clip?start_ms=7300&end_ms=10500&channel=public")[1]
        self.assertEqual(self.pcm(quote_wav), self.pcm(clip_b))

    def test_combined_validation_and_library_draft_audit(self):
        witness, resident_a, resident_b = self.resident_segments()
        q_a = self.quotation(resident_a)
        q_b = self.quotation(resident_b)

        # Different speakers cannot be joined as one resident utterance.
        self.post("/quotes", {"segments": [
            {"revision_id": resident_a["id"]}, {"revision_id": witness["id"]}], **AUTHOR}, 422)
        # A combined quote needs at least two segments.
        self.post("/quotes", {"segments": [{"revision_id": resident_a["id"]}], **AUTHOR}, 422)
        # Unknown revisions are 404.
        self.post("/quotes", {"segments": [
            {"revision_id": resident_a["id"]}, {"revision_id": "rev-999"}], **AUTHOR}, 404)

        combo = self.post("/quotes/combined", {"quote_ids": [q_a["id"], q_b["id"]],
                                                "join": " ", **AUTHOR})
        self.assertEqual(combo["kind"], "combined")
        self.assertEqual(combo["segments"][0]["source_quote_id"], q_a["id"])
        self.assertEqual(self.request(f"/quotes/{combo['id']}")[1]["id"], combo["id"])

        library = self.request("/tools/quotes")[1]["quotes"]
        row = next(item for item in library if item["id"] == combo["id"])
        self.assertEqual((row["kind"], row["status"], row["segment_count"]),
                         ("combined", "Available", 2))
        self.assertEqual((row["duration_ms"], row["gap_ms"], row["speaker"]),
                         (4900, 1100, "North Bank resident"))

        draft = self.post("/tools/edition-drafts", {
            "title": "Joined sentence draft", "actor": AUTHOR["actor"],
            "sections": [{"title": "Resident", "quote_ids": [combo["id"]]}]}, 200)
        self.assertEqual(draft["issues"], [])
        self.assertEqual(self.request("/tools/edition-drafts")[1]["drafts"][0]["id"], draft["id"])

        edition = self.post("/editions", {**self.plan(combo), **AUTHOR})
        trail = self.request(f"/tools/trail/{resident_a['id']}")[1]
        history = next(row for row in trail["history"] if row["id"] == resident_a["id"])
        self.assertIn(combo["id"], history["quote_ids"])
        self.assertTrue(any(item["edition"] == edition["id"] for item in history["citations"]))

        # An open objection on one segment blocks a fresh combined quote.
        self.post("/objections", {"revision_id": resident_a["id"],
                                   "claim": "Check the interruption boundary", **AUTHOR})
        self.post("/quotes", {"segments": [
            {"revision_id": resident_a["id"]}, {"revision_id": resident_b["id"]}], **AUTHOR}, 409)

    def test_compatibility_aliases_for_routes_and_payloads(self):
        _witness, resident_a, resident_b = self.resident_segments()
        combo = self.post("/combined-quotes",
                         {"revision_ids": [resident_a["id"], resident_b["id"]], **AUTHOR})
        cid = combo["id"]
        status, play_wav = self.request(f"/quotes/{cid}/play")
        self.assertEqual(status, 200)
        _status, audio_wav = self.request(f"/quotes/{cid}/audio")
        self.assertEqual(play_wav, audio_wav)
        self.assertEqual(self.request(f"/combined-clip?quote_id={cid}")[1], audio_wav)
        # Alternate object keys and code-point offset aliases resolve the same way.
        aliased = self.post("/quotes/combine", {"parts": [
            {"revision_id": resident_a["id"], "start_offset": 0, "end_offset": 4},
            {"revision_id": resident_b["id"], "start_offset": 0, "end_offset": 6}], **AUTHOR})
        self.assertEqual(aliased["kind"], "combined")
        self.assertEqual((aliased["segments"][0]["start"], aliased["segments"][0]["end"]), (0, 4))
        self.assertEqual(aliased["segments"][0]["excerpt"], "No, ")
        self.assertEqual(aliased["segments"][1]["excerpt"], "The ma")
        # The stored record is readable through the plain quote endpoint too.
        self.assertEqual(self.request(f"/quotes/{aliased['id']}")[1]["id"], aliased["id"])


def build_interrupted_fixture(folder):
    """Synthesize the exact story: resident A, a short chair interruption
    (with a distinctive bleed marker on the resident channel), then resident B
    after a 120 ms gap."""
    folder.mkdir(parents=True, exist_ok=True)
    rate = 16000
    channels = 2
    duration_ms = 6000
    frame_count = rate * duration_ms // 1000
    pcm = bytearray(frame_count * channels * 2)

    def tone(channel, start_ms, end_ms, frequency, marker=None, amplitude=0.30):
        first = start_ms * rate // 1000
        count = (end_ms - start_ms) * rate // 1000
        for index in range(count):
            if marker is not None:
                value = marker
            else:
                value = int(amplitude * 32767 * math.sin(2 * math.pi * frequency * index / rate))
            offset = (first + index) * channels * 2 + channel * 2
            struct.pack_into("<h", pcm, offset, max(-32768, min(32767, value)))

    # channel 0 = floor (chair), channel 1 = public (resident)
    tone(1, 1000, 2600, 180)          # resident: first half of the sentence
    tone(0, 2600, 2700, 140)          # chair interrupts for 100 ms
    tone(1, 2600, 2700, 0, marker=20000)  # interruption bleed/marker on public
    tone(1, 2720, 4600, 240)          # resident: second half, 120 ms later
    tone(1, 3000, 3400, 0, marker=-18000)  # overlapping same-speaker fragment (obs-4)

    wav_path = folder / "northbank.wav"
    with wave.open(str(wav_path), "wb") as audio:
        audio.setparams((channels, 2, rate, frame_count, "NONE", "not compressed"))
        audio.writeframes(bytes(pcm))
    digest = hashlib.sha256(wav_path.read_bytes()).hexdigest()
    spec = {
        "duration_ms": duration_ms,
        "recording_sha256": digest,
        "channels": ["floor", "public"],
        "observations": [
            {"start_ms": 1000, "end_ms": 2600, "channel": "public", "speaker": "resident",
             "text": "We must keep the", "confidence": 0.95},
            {"start_ms": 2600, "end_ms": 2700, "channel": "floor", "speaker": "chair",
             "text": "Hold on a moment.", "confidence": 0.90},
            {"start_ms": 2720, "end_ms": 4600, "channel": "public", "speaker": "resident",
             "text": "path open tonight.", "confidence": 0.95},
            {"start_ms": 3000, "end_ms": 3400, "channel": "public", "speaker": "resident",
             "text": "overlapping fragment", "confidence": 0.92},
        ],
    }
    (folder / "recognition.json").write_text(json.dumps(spec), encoding="utf-8")


class InterruptedResidentScenarioTest(HttpCase):
    def hearing_kwargs(self):
        self.fixture_folder = Path(self.temp.name) / "fixtures"
        build_interrupted_fixture(self.fixture_folder)
        return {"fixtures": self.fixture_folder}

    def test_short_interruption_gap_is_skipped_not_counted(self):
        self.recognize()
        resident_a = self.accept("draft-1")   # 1000-2600 "We must keep the"
        self.accept("draft-2")               # chair interruption, never combined
        resident_b = self.accept("draft-3")   # 2720-4600 "path open tonight."
        overlapping = self.accept("draft-4")  # same-speaker overlap inside B

        combo = self.post("/quotes", {"segments": [
            {"revision_id": resident_a["id"]}, {"revision_id": resident_b["id"]}], **AUTHOR})
        # Auto join restores the English sentence with one space.
        self.assertEqual(combo["excerpt"], "We must keep the path open tonight.")

        preview = self.post("/preview", self.plan(combo), 200)
        citation = preview["sections"][0]["citations"][0]
        anchor = citation["anchor"]
        self.assertEqual((anchor["start_ms"], anchor["end_ms"]), (1000, 4600))
        self.assertEqual((anchor["duration_ms"], anchor["span_ms"], anchor["gap_ms"]),
                         (3480, 3600, 120))
        self.assertEqual([r["from"] for r in anchor["ranges"]],
                         ["00:00:01.000", "00:00:02.720"])
        self.assertEqual([segment["basis"]["observation_id"] for segment in citation["segments"]],
                         ["obs-1", "obs-3"])

        status, combined_wav = self.request(f"/quotes/{combo['id']}/audio")
        self.assertEqual(status, 200)
        with wave.open(io.BytesIO(combined_wav)) as audio:
            self.assertEqual((audio.getnchannels(), audio.getframerate()), (1, 16000))
            combined_pcm = audio.readframes(audio.getnframes())
            self.assertEqual(audio.getnframes(), 3480 * 16)
        samples = struct.unpack("<%dh" % (len(combined_pcm) // 2), combined_pcm)
        # The distinctive interruption bleed marker (20000) must never appear,
        # even though the inter-segment gap is only 120 ms.
        self.assertNotIn(20000, samples)
        gap_window = self.request("/clip?start_ms=2600&end_ms=2720&channel=public")[1]
        gap_values = struct.unpack("<%dh" % (len(self.pcm(gap_window)) // 2), self.pcm(gap_window))
        self.assertIn(20000, gap_values)
        clip_a = self.request("/clip?start_ms=1000&end_ms=2600&channel=public")[1]
        clip_b = self.request("/clip?start_ms=2720&end_ms=4600&channel=public")[1]
        self.assertEqual(combined_pcm, self.pcm(clip_a) + self.pcm(clip_b))

        # Publishing the join carries both pieces of evidence in the snapshot.
        edition = self.post("/editions", {**self.plan(combo), **AUTHOR})
        snapshot = self.request(f"/editions/{edition['id']}")[1]
        saved = snapshot["sections"][0]["citations"][0]
        self.assertEqual([segment["basis"]["observation_id"] for segment in saved["segments"]],
                         ["obs-1", "obs-3"])
        text = self.request(f"/editions/{edition['id']}.txt")[1].decode("utf-8")
        self.assertIn("We must keep the path open tonight.", text)
        self.assertIn("00:00:01.000", text)
        self.assertIn("00:00:02.720", text)

        # The continuation-only quote publishes only segment B: no A audio,
        # no A observation, no A editor responsibility.
        only_b = self.quotation(resident_b)
        partial_edition = self.post("/editions", {**self.plan(only_b), **AUTHOR})
        partial = self.request(f"/editions/{partial_edition['id']}")[1]
        partial_citation = partial["sections"][0]["citations"][0]
        self.assertEqual(partial_citation["basis"]["observation_id"], "obs-3")
        partial_json = json.dumps(partial, ensure_ascii=False)
        partial_text = self.request(f"/editions/{partial_edition['id']}.txt")[1].decode("utf-8")
        for forbidden in ("obs-1", "We must keep the", resident_a["id"], "00:00:01.000"):
            self.assertNotIn(forbidden, partial_json)
            self.assertNotIn(forbidden, partial_text)

        # Overlapping same-speaker intervals are not one interrupted utterance.
        self.post("/quotes", {"segments": [
            {"revision_id": resident_b["id"]}, {"revision_id": overlapping["id"]}], **AUTHOR}, 422)


class JoinHelpersTest(unittest.TestCase):
    def test_auto_join_separates_latin_and_cjk(self):
        self.assertEqual(join_excerpts(["We must keep the", "path open."]),
                         "We must keep the path open.")
        self.assertEqual(join_excerpts(["我们要把", "这条路保住"]), "我们要把这条路保住")
        self.assertEqual(join_excerpts(["Hello ", "world"]), "Hello world")
        self.assertEqual(join_excerpts(["a", "b"], ""), "ab")
        self.assertEqual(join_excerpts(["a", "b"], " — "), "a — b")

    def test_join_clips_sums_only_ranges(self):
        recording = Recording(FIXTURES / "northbank.wav", ("floor", "public"))
        wav = recording.join_clips([
            {"start_ms": 4500, "end_ms": 6200, "channel": "public"},
            {"start_ms": 7300, "end_ms": 10500, "channel": "public"},
        ])
        with wave.open(io.BytesIO(wav)) as audio:
            self.assertEqual((audio.getnchannels(), audio.getframerate(), audio.getnframes()),
                             (1, 16000, 78400))
        with self.assertRaises(Exception):
            recording.join_clips([{"start_ms": 0, "end_ms": 10, "channel": "nope"}])


if __name__ == "__main__":
    unittest.main()
