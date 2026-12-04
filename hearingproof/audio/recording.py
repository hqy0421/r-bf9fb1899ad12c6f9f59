import hashlib
import io
import wave
from pathlib import Path

from ..storage.ledger import RuleError


def timecode(ms):
    minutes, remainder = divmod(ms, 60000)
    seconds, milliseconds = divmod(remainder, 1000)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}.{milliseconds:03}"


class Recording:
    def __init__(self, path, channels):
        self.path = Path(path)
        self.channels = tuple(channels)
        self.digest = hashlib.sha256(self.path.read_bytes()).hexdigest()
        with wave.open(str(self.path), "rb") as audio:
            self.rate = audio.getframerate()
            self.frames = audio.getnframes()
            self.width = audio.getsampwidth()
            if (audio.getnchannels() != len(self.channels) or len(set(self.channels)) != len(self.channels)
                    or self.rate % 1000 or audio.getcomptype() != "NONE"):
                raise ValueError("Recording needs distinct named PCM channels and an integer samples-per-ms clock")
        self.duration = self.frames // (self.rate // 1000)

    def describe(self):
        return {"sha256": self.digest, "duration_ms": self.duration,
                "sample_rate": self.rate, "channels": list(self.channels)}

    def span(self, start, end, channel):
        if (type(start) is not int or type(end) is not int or not 0 <= start < end <= self.duration
                or channel not in self.channels):
            raise RuleError("Use a known channel and a non-empty [start_ms, end_ms) in the recording")
        return {"start_ms": start, "end_ms": end, "channel": channel}

    def mono_interval(self, start, end, channel):
        """Return the raw little-endian PCM bytes of one mono interval."""
        self.span(start, end, channel)
        per_ms = self.rate // 1000
        with wave.open(str(self.path), "rb") as source:
            source.setpos(start * per_ms)
            interleaved = source.readframes((end - start) * per_ms)
        width = self.width
        frame_width = width * len(self.channels)
        index = width * self.channels.index(channel)
        mono = bytearray()
        for offset in range(index, len(interleaved), frame_width):
            mono.extend(interleaved[offset:offset + width])
        return bytes(mono)

    def clip(self, start, end, channel):
        mono = self.mono_interval(start, end, channel)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as audio:
            audio.setparams((1, self.width, self.rate, 0, "NONE", "not compressed"))
            audio.writeframes(mono)
        return buffer.getvalue()

    def join_clips(self, ranges):
        """Concatenate ordered mono ranges back-to-back.

        Only the supplied speech ranges are copied, so every gap between them
        (an interruption, a pause, or a short cross-talk interval) is skipped
        rather than played as part of the speaker's utterance.
        """
        mono = b"".join(self.mono_interval(item["start_ms"], item["end_ms"], item["channel"])
                        for item in ranges)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as audio:
            audio.setparams((1, self.width, self.rate, 0, "NONE", "not compressed"))
            audio.writeframes(mono)
        return buffer.getvalue()
