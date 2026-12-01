"""Offline CAM++ inference pilot; no microphone, profile persistence or identity authority.

The caller supplies a single already segmented, consented speech turn and trusted
local Nix package path. This module cannot establish consent, liveness, a single
speaker, or a calibrated recognition threshold. It is not wired into Assist.
"""
from __future__ import annotations

import ctypes as C
from dataclasses import dataclass
import hashlib
import math
from pathlib import Path
from threading import Lock
from typing import Sequence

MODEL_SHA256 = "98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5"
MODEL_BYTES = 29596979
DIMENSION = 512
SAMPLE_RATE = 16000
MIN_SAMPLES = 2 * SAMPLE_RATE
MAX_SAMPLES = 15 * SAMPLE_RATE
MAX_PROFILES = 32
MAX_EXAMPLES = 8


class _Config(C.Structure):
    _fields_ = [("model", C.c_char_p), ("num_threads", C.c_int32),
                ("debug", C.c_int32), ("provider", C.c_char_p)]


def _normalized(values: Sequence[float]) -> tuple[float, ...]:
    if len(values) != DIMENSION:
        raise ValueError("unexpected embedding dimension")
    result = tuple(float(x) for x in values)
    if not all(math.isfinite(x) for x in result):
        raise ValueError("nonfinite embedding")
    norm = math.hypot(*result)
    if not math.isfinite(norm) or norm < 1e-12:
        raise ValueError("invalid embedding norm")
    return tuple(x / norm for x in result)


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 256 or "\x00" in value:
        raise ValueError("invalid profile reference")
    return value


class SpeakerExtractor:
    """Serial, bounded CPU inference using the tested Sherpa 1.12.38 C ABI.

    Must be constructed and called off the HA event loop. A failed initialization
    or extraction is not an identity result. Model path must be in a trusted
    immutable or private provisioning location; no automatic download.
    """

    def __init__(self, library: Path, model: Path):
        library, model = Path(library), Path(model)
        if not library.is_absolute() or not library.is_file():
            raise ValueError("absolute trusted native library required")
        if not model.is_absolute() or model.is_symlink() or not model.is_file():
            raise ValueError("absolute pinned model file required")
        if model.stat().st_size != MODEL_BYTES:
            raise ValueError("unexpected model length")
        with model.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != MODEL_SHA256:
                raise ValueError("model digest mismatch")
        self._lock = Lock()
        self._extractor = None
        self._lib = C.CDLL(str(library))
        v, f, i = C.c_void_p, C.POINTER(C.c_float), C.c_int32

        def bind(name, restype, *args):
            fn = getattr(self._lib, "SherpaOnnx" + name)
            fn.restype = restype
            fn.argtypes = list(args)
            return fn

        create = bind("CreateSpeakerEmbeddingExtractor", v, C.POINTER(_Config))
        self._destroy = bind("DestroySpeakerEmbeddingExtractor", None, v)
        dim = bind("SpeakerEmbeddingExtractorDim", i, v)
        self._stream = bind("SpeakerEmbeddingExtractorCreateStream", v, v)
        self._accept = bind("OnlineStreamAcceptWaveform", None, v, i, f, i)
        self._finish = bind("OnlineStreamInputFinished", None, v)
        self._ready = bind("SpeakerEmbeddingExtractorIsReady", i, v, v)
        self._compute = bind("SpeakerEmbeddingExtractorComputeEmbedding", f, v, v)
        self._free = bind("SpeakerEmbeddingExtractorDestroyEmbedding", None, f)
        self._close_stream = bind("DestroyOnlineStream", None, v)
        self._config = _Config(str(model).encode(), 1, 0, b"cpu")
        self._extractor = create(C.byref(self._config))
        if not self._extractor:
            raise RuntimeError("local speaker model initialization failed")
        if dim(self._extractor) != DIMENSION:
            self.close()
            raise ValueError("unexpected native embedding dimension")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        with self._lock:
            if self._extractor:
                self._destroy(self._extractor)
                self._extractor = None

    def extract(self, pcm: Sequence[float], *, sample_rate: int) -> tuple[float, ...]:
        """Accept only bounded normalized mono PCM; return normalized features."""
        if type(sample_rate) is not int or sample_rate != SAMPLE_RATE:
            raise ValueError("16 kHz mono PCM required")
        if not MIN_SAMPLES <= len(pcm) <= MAX_SAMPLES:
            raise ValueError("audio length outside pilot bounds")
        if not all(math.isfinite(x) and -1 <= x <= 1 for x in pcm):
            raise ValueError("invalid PCM")
        # Reject near-silence and substantial clipping. These are engineering
        # input checks only, not a speech/single-speaker quality detector.
        rms = math.sqrt(math.fsum(x * x for x in pcm) / len(pcm))
        if rms < 0.003 or sum(abs(x) >= 0.999 for x in pcm) > len(pcm) * 0.01:
            raise ValueError("insufficient signal quality")
        buffer = (C.c_float * len(pcm))(*pcm)
        with self._lock:
            if not self._extractor:
                raise RuntimeError("speaker extractor closed")
            stream = self._stream(self._extractor)
            if not stream:
                raise RuntimeError("speaker stream initialization failed")
            try:
                self._accept(stream, SAMPLE_RATE, buffer, len(pcm))
                self._finish(stream)
                if not self._ready(self._extractor, stream):
                    raise ValueError("speaker extractor not ready")
                features = self._compute(self._extractor, stream)
                if not features:
                    raise RuntimeError("speaker inference failed")
                try:
                    return _normalized(tuple(features[i] for i in range(DIMENSION)))
                finally:
                    self._free(features)
            finally:
                self._close_stream(stream)


@dataclass(frozen=True)
class SpeakerProfile:
    """In-memory candidate only; trusted caller owns enrollment and consent."""

    owner: str
    speaker_ref: str
    model_sha256: str
    examples: tuple[tuple[float, ...], ...]


@dataclass(frozen=True)
class Match:
    speaker_ref: str | None
    status: str


def match_speaker(*, owner: str, embedding: Sequence[float],
                  profiles: Sequence[SpeakerProfile], minimum_similarity: float,
                  minimum_margin: float) -> Match:
    """Conservative nearest-profile pilot, never authentication.

    No default threshold: caller must supply independently calibrated values.
    Require two or more reference samples per candidate. Reject unknown,
    ambiguous, incompatible or invalid profiles rather than assigning a name.
    Similarity is not probability and one embedding cannot detect multiple speakers.
    """
    owner = _identifier(owner)
    if not (math.isfinite(minimum_similarity) and 0 < minimum_similarity <= 1
            and math.isfinite(minimum_margin) and 0 < minimum_margin <= 2):
        raise ValueError("explicit matching thresholds required")
    if len(profiles) > MAX_PROFILES:
        raise ValueError("too many candidate profiles")
    query = _normalized(embedding)
    scores = []
    seen = set()
    for profile in profiles:
        if profile.owner != owner:
            continue
        ref = _identifier(profile.speaker_ref)
        if (ref in seen or profile.model_sha256 != MODEL_SHA256
                or not 2 <= len(profile.examples) <= MAX_EXAMPLES):
            raise ValueError("incompatible or duplicate profile")
        seen.add(ref)
        # Compare with each independently collected example. Use the mean
        # rather than an optimistic maximum over reference examples.
        examples = tuple(_normalized(example) for example in profile.examples)
        score = math.fsum(math.fsum(a * b for a, b in zip(query, sample))
                          for sample in examples) / len(examples)
        scores.append((score, ref))
    if not scores:
        return Match(None, "no_profiles")
    scores.sort(reverse=True)
    top, ref = scores[0]
    if top < minimum_similarity:
        return Match(None, "unknown")
    if len(scores) > 1 and top - scores[1][0] < minimum_margin:
        return Match(None, "ambiguous")
    return Match(ref, "candidate")
