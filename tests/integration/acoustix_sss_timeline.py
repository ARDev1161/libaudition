"""Independent sample-clock validation and low-level separation metrics.

The archived capture stamp identifies the input hop, not algorithmic
delay. Calibrate one delay using a separate single-source reference and
freeze it before scoring the held-out multi-source scene. Missing frames
remain missing; zero fill is explicit and coverage must be reported.
"""
import csv
from pathlib import Path
import math
import numpy as np


def load_frames(index_path, pcm_path, input_frames, sample_rate, hop, expected_count):
    if any(type(v) is not int or v<=0 for v in (input_frames,sample_rate,hop)) or input_frames%hop:
        raise ValueError("invalid sample clock")
    if type(expected_count) is not int or expected_count<0:
        raise ValueError("invalid native separated-frame count")
    if Path(pcm_path).stat().st_size%4:
        raise ValueError("fractional float sample")
    pcm=np.fromfile(pcm_path,dtype="<f4")
    if not np.all(np.isfinite(pcm)):
        raise ValueError("nonfinite separated PCM")
    result={};cursor=0
    fields=["hop","track_id","capture_ns","sequence","offset_samples","count"]
    with Path(index_path).open(newline="") as f:
        reader=csv.DictReader(f)
        if reader.fieldnames!=fields:raise ValueError("invalid separation trace header")
        for row in reader:
            if None in row or any(row[k] is None for k in fields):
                raise ValueError("malformed separation trace row")
            h,ident,stamp,seq,offset,count=[int(row[k]) for k in fields]
            if not 0<=h<input_frames//hop or ident<0 or seq!=h or stamp!=h*hop*1000000000//sample_rate:
                raise ValueError("separation trace clock or identity mismatch")
            key=(h,ident)
            if key in result or offset!=cursor or count!=hop or cursor+count>len(pcm):
                raise ValueError("separation trace overlap, gap or duplicate")
            result[key]=pcm[cursor:cursor+count].copy()
            cursor+=count
    if cursor!=len(pcm) or len(result)!=expected_count:
        raise ValueError("PCM/index/native summary count mismatch")
    return result


def align_track(frames, assignments, input_frames, hop, delay):
    """Map actual assigned hop to reference sample time with frozen delay.

    Assignments come from independent spatial association, not audio
    similarity. Each present frame is copied once; missing hops are
    zero-filled for coverage-aware metrics and separately masked.
    """
    if type(delay) is not int or delay<0:
        raise ValueError("expected nonnegative calibrated delay in samples")
    y=np.zeros(input_frames,dtype=np.float64);mask=np.zeros(input_frames,dtype=bool)
    for h,ident in assignments.items():
        if (h,ident) not in frames:continue
        pcm=frames[h,ident]
        start=h*hop-delay
        end=start+len(pcm)
        lo=max(start,0);hi=min(end,input_frames)
        if lo>=hi:continue
        if np.any(mask[lo:hi]):
            raise ValueError("overlapping aligned frame assignments")
        y[lo:hi]=pcm[lo-start:hi-start];mask[lo:hi]=True
    return y,mask


def si_sdr(reference, estimate):
    """Zero-mean SI-SDR in dB; degenerate undefined scores stay missing."""
    r=np.asarray(reference,dtype=np.float64);y=np.asarray(estimate,dtype=np.float64)
    if r.shape!=y.shape or r.ndim!=1 or not r.size or not np.all(np.isfinite(r)) or not np.all(np.isfinite(y)):
        raise ValueError("invalid aligned PCM")
    r=r-r.mean();y=y-y.mean()
    power=r@r
    if power<=0 or y@y<=0:return None
    target=(y@r/power)*r
    signal=target@target
    residual=y-target
    noise=residual@residual
    if signal<=0 or noise<=0:return None
    return float(10*math.log10(signal/noise))


def calibrate_delay(reference, estimate, observed, max_delay):
    """Single-source alignment probe; no per-evaluation lag search."""
    r=np.asarray(reference,dtype=np.float64);y=np.asarray(estimate,dtype=np.float64)
    observed=np.asarray(observed,dtype=bool)
    if r.ndim!=1 or r.shape!=y.shape or r.shape!=observed.shape or not np.all(np.isfinite(r)) or not np.all(np.isfinite(y)) or type(max_delay) is not int or not 0<=max_delay<len(r):
        raise ValueError("invalid calibration input")
    scores=[]
    for lag in range(max_delay+1):
        mask=observed[lag:]
        a=r[:len(r)-lag][mask];b=y[lag:][mask]
        if len(a)<128:continue
        a=a-a.mean();b=b-b.mean()
        power=(a@a)*(b@b)
        if power>0:
            scores.append((abs(float(a@b/math.sqrt(power))),lag,len(a)))
    if not scores:return None
    scores.sort(key=lambda s:(-s[0],s[1]))
    corr,lag,n=scores[0]
    if corr<.2:return None
    return {"delay":lag,"correlation":corr,"matched_samples":n,
            "runner_up_correlation":scores[1][0] if len(scores)>1 else None}
