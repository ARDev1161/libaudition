#!/usr/bin/env python3
"""Recreate independent analytic reference stems, verifying the frozen input."""
import argparse
import json
from pathlib import Path
import wave
import numpy as np
from generate_spatial_fixtures import FS, SCENES, signal
from acoustix_native_trace_metrics import sha256


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--fixtures",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    args=p.parse_args()
    oracle=args.fixtures/"ground_truth.json"
    manifest=json.loads(oracle.read_text())
    if manifest["generator"]!="analytic-far-field-v1" or manifest["sample_rate_hz"]!=FS:
        raise ValueError("unsupported analytic fixture")
    args.output.mkdir(parents=True,exist_ok=False)
    result={"schema":"libaudition.analytic-stems.v1","oracle_sha256":sha256(oracle),"sample_rate_hz":FS,"scenes":{}}
    for name,scene in SCENES.items():
        ref=manifest["scenes"][name]
        wav=args.fixtures/ref["file"]
        if ref["sources"]!=scene["sources"] or ref["frames"]!=round(scene["duration"]*FS) or sha256(wav)!=ref["sha256"]:
            raise ValueError("frozen fixture identity mismatch")
        with wave.open(str(wav),"rb") as f:
            if f.getnchannels()!=6 or f.getframerate()!=FS or f.getsampwidth()!=2 or f.getnframes()!=ref["frames"]:
                raise ValueError("unexpected source WAV")
            reference=np.frombuffer(f.readframes(f.getnframes()),dtype="<i2").reshape(-1,6)[:,0]/32767.
        total=np.zeros(ref["frames"],dtype=np.float64)
        stems={}
        for source in scene["sources"]:
            samples=np.fromiter((signal(source,n/FS) for n in range(ref["frames"])),dtype=np.float64).astype("<f4")
            total+=samples
            path=args.output/f"{name}-{source['id']}.f32le"
            samples.tofile(path)
            stems[source["id"]]={"file":path.name,"sha256":sha256(path),"frames":len(samples)}
        # Channel 0 is defined at the array center. Match its independent
        # generated clean mixture within one PCM16 quantization unit.
        if np.max(np.abs(total-reference))>1.1/32767:
            raise ValueError("reference stems do not reconstruct channel 0")
        result["scenes"][name]={"wav_sha256":ref["sha256"],"stems":stems}
    (args.output/"stems.json").write_text(json.dumps(result,indent=2,sort_keys=True)+"\n")

if __name__=="__main__":main()
