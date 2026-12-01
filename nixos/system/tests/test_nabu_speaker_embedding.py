"""Synthetic speaker adapter tests; never use real people or recordings."""
import importlib.util
import math
import os
import random
from pathlib import Path
import sys
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "_nabu_speaker_embedding", Path(__file__).resolve().parents[1] / "nabu" / "speaker_embedding.py"
)
speaker = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = speaker
spec.loader.exec_module(speaker)


def vector(*values):
    return tuple(values) + (0.0,) * (speaker.DIMENSION - len(values))


def profile(ref, *examples, owner="owner-a", digest=speaker.MODEL_SHA256):
    return speaker.SpeakerProfile(owner, ref, digest, examples)


class SpeakerMatchingTest(unittest.TestCase):
    def match(self, profiles, query=None, **options):
        arguments = dict(owner="owner-a", embedding=vector(1, 0) if query is None else query,
                         profiles=profiles, minimum_similarity=0.8, minimum_margin=0.1)
        arguments.update(options)
        return speaker.match_speaker(**arguments)

    def test_candidate_with_clear_margin(self):
        a = profile("synthetic-a", vector(1, 0), vector(0.98, 0.02))
        b = profile("synthetic-b", vector(0, 1), vector(0.01, 1))
        self.assertEqual(self.match([a, b]), speaker.Match("synthetic-a", "candidate"))

    def test_unknown_below_threshold(self):
        a = profile("synthetic-a", vector(0, 1), vector(0, 1))
        self.assertEqual(self.match([a]), speaker.Match(None, "unknown"))

    def test_ambiguity_and_ties_rejected(self):
        a = profile("a", vector(1, 0), vector(1, 0))
        b = profile("b", vector(1, 0.1), vector(1, 0.1))
        self.assertEqual(self.match([a, b]), speaker.Match(None, "ambiguous"))
        self.assertEqual(self.match([a, profile("b", *a.examples)]),
                         speaker.Match(None, "ambiguous"))

    def test_owner_isolation_and_empty_profiles(self):
        other = profile("other-owner", vector(1, 0), vector(1, 0), owner="owner-b")
        self.assertEqual(self.match([other]), speaker.Match(None, "no_profiles"))
        self.assertEqual(self.match([]), speaker.Match(None, "no_profiles"))

    def test_mean_not_optimistic_best_sample(self):
        a = profile("a", vector(1, 0), vector(0, 1))
        self.assertEqual(self.match([a]), speaker.Match(None, "unknown"))

    def test_invalid_profiles_are_not_used(self):
        valid = profile("a", vector(1, 0), vector(1, 0))
        for profiles in ([profile("a", vector(1, 0))], [valid, valid],
                         [profile("a", *valid.examples, digest="bad")],
                         [profile("a", vector(0, 0), vector(1, 0))],
                         [profile("a", vector(float("nan")), vector(1, 0))]):
            with self.subTest(profiles=len(profiles)), self.assertRaises(ValueError):
                self.match(profiles)

    def test_explicit_calibrated_parameters_required(self):
        for options in (dict(minimum_similarity=0), dict(minimum_margin=0),
                        dict(minimum_similarity=math.nan), dict(minimum_margin=math.inf),
                        dict(minimum_similarity=1.1)):
            with self.assertRaises(ValueError):
                self.match([], **options)
        with self.assertRaises(ValueError):
            self.match([profile("a", vector(1), vector(1))] * 33)
        for query in ([], vector(0), vector(math.inf)):
            with self.assertRaises(ValueError):
                self.match([], query=query)

    def test_model_integrity_checked_before_loading_library(self):
        with tempfile.TemporaryDirectory() as root:
            library = Path(root) / "not-a-library.so"
            library.write_bytes(b"synthetic invalid library")
            model = Path(root) / "model.onnx"
            model.write_bytes(b"synthetic invalid model")
            with self.assertRaisesRegex(ValueError, "model length"):
                speaker.SpeakerExtractor(library, model)
            link = Path(root) / "link.onnx"
            link.symlink_to(model)
            with self.assertRaisesRegex(ValueError, "pinned model"):
                speaker.SpeakerExtractor(library, link)

class NativeSmokeTest(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("NABU_SPEAKER_PILOT_LIBRARY")
                         and os.environ.get("NABU_SPEAKER_PILOT_MODEL"),
                         "explicit local native model paths not provided")
    def test_native_inference_and_closed_extractor(self):
        library = Path(os.environ["NABU_SPEAKER_PILOT_LIBRARY"])
        model = Path(os.environ["NABU_SPEAKER_PILOT_MODEL"])
        rng = random.Random(11)
        pcm = tuple(0.1 * math.sin(2 * math.pi * 170 * i / speaker.SAMPLE_RATE)
                    * (0.5 + 0.5 * math.sin(2 * math.pi * 3 * i / speaker.SAMPLE_RATE))
                    + 0.02 * (rng.random() - 0.5)
                    for i in range(3 * speaker.SAMPLE_RATE))
        with speaker.SpeakerExtractor(library, model) as extractor:
            for bad, rate in ((pcm, 8000), (pcm[:100], 16000),
                              ((0.0,) * speaker.MIN_SAMPLES, 16000),
                              ((1.0,) * speaker.MIN_SAMPLES, 16000)):
                with self.assertRaises(ValueError):
                    extractor.extract(bad, sample_rate=rate)
            a = extractor.extract(pcm, sample_rate=16000)
            b = extractor.extract(pcm, sample_rate=16000)
            self.assertEqual(len(a), speaker.DIMENSION)
            self.assertAlmostEqual(math.hypot(*a), 1.0, places=6)
            self.assertLess(max(abs(x - y) for x, y in zip(a, b)), 1e-4)
        extractor.close()
        with self.assertRaises(RuntimeError):
            extractor.extract(pcm, sample_rate=16000)


if __name__ == "__main__":
    unittest.main()
