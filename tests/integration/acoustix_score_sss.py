#!/usr/bin/env python3
"""Native separated PCM diagnostics against independent analytic center stems.

Use static scene for alignment calibration only; evaluate held-out moving
and overlapping sources without per-source/per-scene lag retuning.
"""
import argparse
from collections import defaultdict
import csv
import json
import math
from pathlib import Path
import wave
import numpy as np

from acoustix_native_trace_metrics import match, sha256
from acoustix_sss_timeline import load_frames, align_track, calibrate_delay, si_sdr


def native_inputs(fixtures,stems,case,directory):
    oracle_path=fixtures/"ground_truth.json"
    oracle=json.loads(oracle_path.read_text())
    scene=oracle["scenes"][case];fs=oracle["sample_rate_hz"];n=scene["frames"];hop=128
    manifest=json.loads((stems/"stems.json").read_text())
    entry=manifest["scenes"][case]
    wav=fixtures/scene["file"]
    if manifest["oracle_sha256"]!=sha256(oracle_path) or entry["wav_sha256"]!=sha256(wav) or entry["wav_sha256"]!=scene["sha256"]:
        raise ValueError("reference/input identity mismatch")
    summary=json.loads((directory/"summary.json").read_text())
    if (summary["schema"]!="libaudition.offline-integration.v1" or summary["input_frames"]!=n or
        summary["sample_rate_hz"]!=fs or summary["hops"]!=n//hop or summary["recorder_drops"]!=0):
        raise ValueError("native summary clock/recorder mismatch")
    refs={}
    for source in scene["sources"]:
        meta=entry["stems"][source["id"]];path=stems/meta["file"]
        if meta["sha256"]!=sha256(path) or meta["frames"]!=n or path.stat().st_size!=4*n:
            raise ValueError("stem identity mismatch")
        refs[source["id"]]=np.fromfile(path,dtype="<f4").astype(float)
        if not np.all(np.isfinite(refs[source["id"]])):raise ValueError("nonfinite source stem")
    if set(refs)!=set(entry["stems"]):raise ValueError("unexpected stem identity")
    with wave.open(str(wav),"rb") as f:
        mix=np.frombuffer(f.readframes(n),dtype="<i2").reshape(-1,oracle["channels"])[:,0]/32767.
    if refs and np.max(np.abs(sum(refs.values())-mix))>1.1/32767:
        raise ValueError("stem mixture inconsistency")
    frames=load_frames(directory/"separated_frames.csv",directory/"separated_pcm.f32le",n,fs,hop,summary["separated_frames"])
    obs=defaultdict(list);seen=set()
    with (directory/"observations.csv").open(newline="") as f:
        for r in csv.DictReader(f):
            if r["kind"]!="track":continue
            h,id=int(r["hop"]),int(r["id"])
            o={k:float(r[k]) for k in ("x","y","z")}
            if not 0<=h<n//hop or id<0 or (h,id) in seen or not all(math.isfinite(x) for x in o.values()) or abs(math.sqrt(sum(x*x for x in o.values()))-1)>.02:
                raise ValueError("invalid native track observation")
            seen.add((h,id));obs[h].append({"id":id,**o})
    if len(seen)!=summary["track_observations"] or not frames.keys()<=seen:
        raise ValueError("separated frame lacks actual trace track")
    return scene,fs,n,hop,refs,mix,frames,obs


def associate(scene,obs,fs,hop,delay):
    assignments={s["id"]:{} for s in scene["sources"]}
    for h,tracks in obs.items():
        t=(h*hop+hop/2-delay)/fs
        active=[]
        for s in scene["sources"]:
            if s["start_s"]<=t<s["end_s"]:
                f=(t-s["start_s"])/(s["end_s"]-s["start_s"])
                active.append((s["id"],s["azimuth_start_deg"]+f*(s["azimuth_end_deg"]-s["azimuth_start_deg"])))
        active.sort();tracks=sorted(tracks,key=lambda x:x["id"])
        for i,j,_ in match(active,tracks,45.):
            assignments[active[i][0]][h]=tracks[j]["id"]
    return assignments


def db_ratio(num,den):
    return float(10*math.log10(num/den)) if num>0 and den>0 else None


def score_case(value,delay):
    scene,fs,n,hop,refs,mix,frames,obs=value
    assignments=associate(scene,obs,fs,hop,delay)
    output={}
    t=np.arange(n)/fs
    for s in scene["sources"]:
        name=s["id"];reference=refs[name]
        y,present=align_track(frames,assignments[name],n,hop,delay)
        active=(t>=s["start_s"])&(t<s["end_s"])
        others=[v for k,v in refs.items() if k!=name]
        interference=sum(others) if others else np.zeros(n)
        other_active=np.zeros(n,dtype=bool)
        for other in scene["sources"]:
            if other["id"]!=name:other_active|=(t>=other["start_s"])&(t<other["end_s"])
        overlap=active&other_active
        coverage=float(present[active].mean())
        a=si_sdr(reference[active],y[active]) if np.any(present&active) else None
        # SI-SDRi and interference projection only on shared activity.
        # Missing output is represented by zero in the complete interval,
        # but a wholly absent stream remains unmeasured, not a zero score.
        out=base=None
        leakage=gain=None
        if overlap.sum()>=128 and np.any(present&overlap):
            r=reference[overlap];b=interference[overlap];e=y[overlap]
            out=si_sdr(r,e);base=si_sdr(r,mix[overlap])
            X=np.stack((r-r.mean(),b-b.mean()),axis=1)
            coef,_,rank,_=np.linalg.lstsq(X,e-e.mean(),rcond=None)
            if rank==2:
                target=X[:,0]*coef[0];intr=X[:,1]*coef[1]
                leakage=db_ratio(intr@intr,target@target)
                gain=db_ratio(target@target,X[:,0]@X[:,0])
        output[name]={"active_coverage":coverage,"active_si_sdr_db":a,
            "overlap_samples":int(overlap.sum()),"overlap_coverage":float(present[overlap].mean()) if overlap.any() else None,
            "overlap_si_sdr_db":out,"mixture_overlap_si_sdr_db":base,
            "overlap_si_sdri_db":out-base if out is not None and base is not None else None,
            "interference_to_target_projection_db":leakage,"target_projection_gain_db":gain}
    return output


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("fixtures","stems","replay","output"):p.add_argument("--"+name,required=True,type=Path)
    a=p.parse_args()
    replay_report_path=a.replay/"report.json"
    replay_report=json.loads(replay_report_path.read_text())
    if replay_report["schema"]!="libaudition.native-spatial-ab.v1":
        raise ValueError("unexpected replay identity")
    result={"schema":"libaudition.analytic-sss-diagnostic.v1","profiles":{},
            "replay_report_sha256":sha256(replay_report_path),
            "roles":replay_report["roles"],"libaudition_base_commit":replay_report["libaudition_commit"],
            "runner_source_sha256":replay_report["runner_source_sha256"],
            "stem_manifest_sha256":sha256(a.stems/"stems.json"),
            "oracle_sha256":sha256(a.fixtures/"ground_truth.json"),
            "note":"Analytic far-field PCM, not real speech or room recordings. Fixed single-source calibration; missing data is not a quality pass."}
    for profile in ("default","horizontal"):
        result["profiles"][profile]={}
        for role in ("upstream","dev"):
            provenance={}
            for case in ("static","moving","two","silence"):
                directory=a.replay/profile/case/"0"/role
                recorded=replay_report["profiles"][profile][case]
                if "--trace-sss" not in recorded["configuration"]["runner_flags"]:
                    raise ValueError("native replay did not request separation trace")
                measured=recorded["roles"][role]["samples"][0]
                if (measured["observation_sha256"]!=sha256(directory/"observations.csv") or
                        measured["summary_sha256"]!=sha256(directory/"summary.json")):
                    raise ValueError("replay trace identity mismatch")
                provenance[case]={k:sha256(directory/k) for k in ("observations.csv","summary.json","separated_frames.csv","separated_pcm.f32le")}
                # Validate all native outputs, including silence and missing
                # calibration arms, before assigning any quality status.
                native_inputs(a.fixtures,a.stems,case,directory)
            static=native_inputs(a.fixtures,a.stems,"static",a.replay/profile/"static"/"0"/role)
            scene,fs,n,hop,refs,mix,frames,obs=static
            ass=associate(scene,obs,fs,hop,0)
            y,mask=align_track(frames,ass["a"],n,hop,0)
            calibration=calibrate_delay(refs["a"],y,mask,max_delay=1024)
            row={"calibration":calibration,"cases":{},"trace_sha256":provenance,"status":"MEASURED_ANALYTIC" if calibration else "BLOCKED_NO_CALIBRATION"}
            if calibration is not None:
                for case in ("moving","two"):
                    v=native_inputs(a.fixtures,a.stems,case,a.replay/profile/case/"0"/role)
                    row["cases"][case]=score_case(v,calibration["delay"])
            result["profiles"][profile][role]=row
    a.output.write_text(json.dumps(result,indent=2,sort_keys=True,allow_nan=False)+"\n")
    print(json.dumps(result,indent=2))
if __name__=="__main__":main()
