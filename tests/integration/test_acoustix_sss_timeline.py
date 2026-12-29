import csv
import tempfile
import unittest
from pathlib import Path
import numpy as np
from acoustix_sss_timeline import load_frames, align_track, si_sdr, calibrate_delay
from acoustix_score_sss import score_case


class SeparationTimeline(unittest.TestCase):
    def write(self, folder, rows, pcm):
        folder=Path(folder)
        index=folder/"separated_frames.csv"
        data=folder/"separated_pcm.f32le"
        with index.open("w",newline="") as f:
            w=csv.writer(f);w.writerow(["hop","track_id","capture_ns","sequence","offset_samples","count"]);w.writerows(rows)
        np.asarray(pcm,dtype="<f4").tofile(data)
        return index,data

    def test_gap_is_not_concatenated_and_delay_is_explicit(self):
        with tempfile.TemporaryDirectory() as d:
            idx,pcm=self.write(d,[(1,8,8000000,1,0,128),(3,8,24000000,3,128,128)],np.r_[np.ones(128),np.full(128,2)])
            frames=load_frames(idx,pcm,512,16000,128,2)
            y,mask=align_track(frames,{1:8,3:8},512,128,delay=128)
            np.testing.assert_array_equal(y[:128],1)
            np.testing.assert_array_equal(y[128:256],0)
            np.testing.assert_array_equal(y[256:384],2)
            self.assertEqual(mask.sum(),256)

    def test_reject_duplicate_timestamp_offset_nonfinite_and_incomplete_count(self):
        with tempfile.TemporaryDirectory() as d:
            good=(1,8,8000000,1,0,128)
            bad_rows=[
                ([good,(1,8,8000000,1,128,128)],np.ones(256),2),
                ([(1,8,9000000,1,0,128)],np.ones(128),1),
                ([(1,8,8000000,2,0,128)],np.ones(128),1),
                ([(1,8,8000000,1,1,128)],np.ones(129),1),
                ([good],np.r_[np.ones(127),np.nan],1),
                ([good],np.ones(127),1),
                ([good],np.ones(128),2)]
            for rows,data,count in bad_rows:
                with self.subTest(rows=rows,count=count):
                    idx,pcm=self.write(d,rows,data)
                    with self.assertRaises(ValueError):load_frames(idx,pcm,512,16000,128,count)

    def test_delay_calibration_and_no_signal_fail_closed(self):
        s=np.random.default_rng(5).normal(size=2048)
        y=np.r_[np.zeros(96),s[:-96]]
        self.assertEqual(calibrate_delay(s,y,np.ones(len(y),dtype=bool),max_delay=256)["delay"],96)
        self.assertIsNone(calibrate_delay(s,np.zeros_like(s),np.ones(len(s),dtype=bool),max_delay=256))
        self.assertIsNone(si_sdr(s,np.zeros_like(s)))

    def test_assigned_streams_do_not_turn_missing_source_into_quality(self):
        n=512;fs=16000;hop=128
        a=np.random.default_rng(5).normal(size=n)
        b=np.random.default_rng(7).normal(size=n)
        sources=[{"id":"a","start_s":0.,"end_s":n/fs,"azimuth_start_deg":0.,"azimuth_end_deg":0.},
                 {"id":"b","start_s":0.,"end_s":n/fs,"azimuth_start_deg":90.,"azimuth_end_deg":90.}]
        observations={h:[{"id":8,"x":1.,"y":0.,"z":0.}] for h in range(4)}
        frames={(h,8):(a+.1*b)[h*hop:(h+1)*hop] for h in range(4)}
        result=score_case(({"sources":sources},fs,n,hop,{"a":a,"b":b},a+b,frames,observations),0)
        self.assertEqual(result["a"]["active_coverage"],1.)
        self.assertGreater(result["a"]["overlap_si_sdri_db"],15.)
        self.assertEqual(result["b"]["active_coverage"],0.)
        self.assertIsNone(result["b"]["overlap_si_sdri_db"])

    def test_si_sdr_scale_invariant_but_not_noise_invariant(self):
        s=np.random.default_rng(5).normal(size=2000)
        n=np.random.default_rng(8).normal(size=2000)
        self.assertAlmostEqual(si_sdr(s,s+n*.1),si_sdr(s,(s+n*.1)*.2),places=10)
        self.assertGreater(si_sdr(s,s+n*.1),si_sdr(s,s+n)+15)


if __name__=="__main__":unittest.main()
