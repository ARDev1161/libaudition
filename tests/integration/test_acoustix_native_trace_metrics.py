"""Hand-derived geometric trace fixtures; not acoustic quality claims."""
import math
import unittest
import json
import hashlib
import tempfile
import wave
from pathlib import Path

from acoustix_native_trace_metrics import score, match, manifest_for_replay


def source(id="a", start=0.0, end=.024, bearing=0.0):
    return dict(id=id, start_s=start, end_s=end,
                azimuth_start_deg=bearing, azimuth_end_deg=bearing)


def row(hop, kind="proposal", id=-1, bearing=0.0, elevation=0.0):
    a, e = map(math.radians, (bearing, elevation))
    return dict(hop=hop, kind=kind, id=id, x=math.cos(a)*math.cos(e),
                y=math.sin(a)*math.cos(e), z=math.sin(e), activity=.5)


class NativeTrace(unittest.TestCase):
    def test_matching_is_max_cardinality_not_nearest_greedy(self):
        references = [("a", 0), ("b", 40)]
        detections = [row(0, bearing=10), row(0, bearing=-25)]
        self.assertEqual([(a, b) for a, b, _ in match(references, detections, 35)], [(0, 1), (1, 0)])

    def test_repeated_proposal_ids_are_slots_not_tracks(self):
        result = score([source(), source("b", bearing=90)],
                       [row(h, bearing=a) for h in range(3) for a in (0, 90)],
                       384, 16000, 128, 45)
        self.assertEqual(result["ssl"]["candidate_recall"], 1.0)
        self.assertEqual(result["ssl"]["candidate_precision"], 1.0)

    def test_single_track_cannot_match_two_voices(self):
        result = score([source(), source("b", bearing=20)],
                       [row(h, "track", 1, 10) for h in range(3)],
                       384, 16000, 128, 45)
        self.assertEqual(result["sst"]["source_recall"], 0.5)
        self.assertEqual(result["sst"]["source_precision"], 1.0)
        self.assertAlmostEqual(result["sst"]["idf1"], 2/3)
        self.assertIsNone(result["sst"]["birth_latency_ms"])

    def test_id_switches_and_global_identity(self):
        result = score([source()], [row(0,"track",1),row(1,"track",1),row(2,"track",2)],
                       384,16000,128,45)
        self.assertEqual(result["sst"]["id_switches"],1)
        self.assertAlmostEqual(result["sst"]["idf1"],2/3)
        self.assertEqual(result["sst"]["source_recall"],1.0)

    def test_silence_polar_rejection_and_missing_sss(self):
        result = score([source(end=.008)], [row(0,elevation=90),row(1,bearing=0)],
                       384,16000,128,45)
        self.assertEqual(result["ssl"]["candidate_recall"],0)
        self.assertEqual(result["ssl"]["candidate_precision"],0)
        self.assertAlmostEqual(result["ssl"]["false_candidates_per_second"],2/.024)
        self.assertIsNone(result["ssl"]["azimuth_median_deg"])
        self.assertEqual(result["sss"],{})

    def test_duplicate_track_ids_rejected(self):
        with self.assertRaisesRegex(ValueError,"duplicate track"):
            score([source()], [row(0,"track",1),row(0,"track",1)],384,16000,128,45)

    def test_bad_trace_dimensions_and_nonunit_directions_rejected(self):
        with self.assertRaisesRegex(ValueError,"hop"):
            score([source()], [row(3)],384,16000,128,45)
        r=row(0);r["x"]=0.1
        with self.assertRaisesRegex(ValueError,"unit"):
            score([source()], [r],384,16000,128,45)

    def test_no_oracle_silence_is_not_perfect_recall(self):
        result = score([], [],384,16000,128,45)
        self.assertIsNone(result["ssl"]["candidate_recall"])
        self.assertIsNone(result["sst"]["idf1"])
        self.assertEqual(result["ssl"]["false_candidates_per_second"],0.0)

    def test_azimuth_wrap(self):
        result=score([source(bearing=179)], [row(h,bearing=-179) for h in range(3)],384,16000,128,45)
        self.assertAlmostEqual(result["ssl"]["azimuth_median_deg"],2.0)


class ManifestValidation(unittest.TestCase):
    def setUp(self):
        self.dir=tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        root=Path(self.dir.name)
        self.wav=root/"static.wav"
        with wave.open(str(self.wav),"wb") as f:
            f.setnchannels(6);f.setsampwidth(2);f.setframerate(16000)
            f.writeframes(bytes(384*6*2))
        self.oracle=root/"oracle.json"
        self.config={"hop_samples":128,"microphone_channels":[1,2,3,4],
                     "microphones_m":[[-.032,0.],[0.,-.032],[.032,0.],[0.,.032]],
                     "speed_of_sound_mps":343.}
        data={"schema":"libaudition.spatial-fixture.v1","sample_rate_hz":16000,
              "channels":6,**{k:v for k,v in self.config.items() if k!="hop_samples"},
              "scenes":{"static":{"sha256":hashlib.sha256(self.wav.read_bytes()).hexdigest(),
                                  "file":self.wav.name,"frames":384,"sources":[source()]}}}
        self.oracle.write_text(json.dumps(data))
        self.trace=root/"observations.csv"
        self.trace.write_text("hop,kind,id,x,y,z,activity\n0,track,1,1,0,0,0.5\n")
        self.summary=root/"summary.json"
        self.s={"schema":"libaudition.offline-integration.v1","sample_rate_hz":16000,
                "input_frames":384,"hops":3,"recorder_drops":0,"potential_observations":0,
                "track_observations":1,"separated_frames":1}
        self.summary.write_text(json.dumps(self.s))

    def make(self,commit="a"*40):
        return manifest_for_replay(self.wav,self.oracle,"static",self.trace,self.summary,self.config,
                                   odas_repository="introlab/odas",odas_commit_sha=commit)

    def test_actual_sha_and_missing_sss(self):
        m=self.make()
        self.assertEqual(m["input_wav_sha256"],hashlib.sha256(self.wav.read_bytes()).hexdigest())
        self.assertEqual(m["sss"],{})
        self.assertEqual(m["sst"]["source_recall"],1/3)

    def test_bad_commit_not_accepted(self):
        with self.assertRaisesRegex(ValueError,"commit SHA"): self.make("wrong")

    def test_unknown_geometry_rejected(self):
        self.config["microphone_channels"]=[1,3,2,4]
        with self.assertRaisesRegex(ValueError,"geometry"): self.make()

    def test_dropped_trace_rejected(self):
        self.s["recorder_drops"]=1
        self.summary.write_text(json.dumps(self.s))
        with self.assertRaisesRegex(ValueError,"dropped"): self.make()

    def test_trace_count_mismatch_rejected(self):
        self.s["track_observations"]=2
        self.summary.write_text(json.dumps(self.s))
        with self.assertRaisesRegex(ValueError,"count mismatch"): self.make()

    def test_wav_mutation_rejected(self):
        self.wav.write_bytes(self.wav.read_bytes()+b"trailing")
        with self.assertRaisesRegex(ValueError,"frozen oracle"): self.make()

if __name__=="__main__": unittest.main()
