#!/usr/bin/env python3
"""Linux benchmark driver for equally configured, separately built ODAS arms."""
import argparse
import json
import os
from pathlib import Path
import platform
import re
import statistics
import subprocess

from acoustix_native_trace_metrics import manifest_for_replay, sha256
from acoustix_spatial_paired_ab import compare


def linked_library(executable, expected):
    output = subprocess.check_output(["ldd", str(executable)], text=True)
    for line in output.splitlines():
        match = re.search(r"\blibodas\.so[^ ]*\s+=>\s+(\S+)", line)
        if match and Path(match[1]).resolve() == expected.resolve():
            return
    raise ValueError(f"{executable} is not linked to expected {expected}")


# This runner uses the fixed native ReSpeaker geometry, not arbitrary
# oracle geometry. Refuse mismatched inputs before executing any arm.
FIXTURE_GEOMETRY = {
    "sample_rate_hz": 16000, "channels": 6,
    "microphone_channels": [1, 2, 3, 4],
    "microphones_m": [[-0.032, 0.0], [0.0, -0.032], [0.032, 0.0], [0.0, 0.032]],
    "speed_of_sound_mps": 343.0,
}


def run_native(executable, wav, directory, flags, timer):
    directory.mkdir(parents=True)
    log = directory / "runner.log"
    # Launch GNU time separately, so the measured child does not inherit
    # the Python process's much larger pre-exec peak RSS.
    timing = directory / "runtime.txt"
    with log.open("w") as out:
        child = subprocess.run([str(timer), "-f", "%U %S %e %M", "-o", str(timing),
                                str(executable), str(wav), str(directory), *flags],
                               stdout=out, stderr=subprocess.STDOUT,
                               env={**os.environ, "LC_ALL":"C"})
    if child.returncode:
        raise RuntimeError(f"native {child.returncode}: {log.read_text()}")
    user, system, elapsed, rss = timing.read_text().split()
    return {"cpu_s":float(user)+float(system), "wall_s":float(elapsed),
            "peak_rss_kib":int(rss)}


def main():
    if platform.system() != "Linux":
        raise SystemExit("native Linux benchmark requires ldd and GNU time RSS in KiB")
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--fixtures",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    p.add_argument("--libaudition-commit",required=True)
    p.add_argument("--trace-sss", action="store_true")
    p.add_argument("--time-tool",type=Path,default=Path("/usr/bin/time"))
    p.add_argument("--repeat",type=int,default=3)
    p.add_argument("--profiles",nargs="+",choices=("default","horizontal"), default=["default","horizontal"])
    for role in ("upstream","dev"):
        p.add_argument("--"+role+"-runner",type=Path,required=True)
        p.add_argument("--"+role+"-libodas",type=Path,required=True)
        p.add_argument("--"+role+"-commit",required=True)
    a=p.parse_args()
    if not 1 <= a.repeat <= 30 or len(a.profiles)!=len(set(a.profiles)):
        raise ValueError("repeat must be 1..30 and profiles must be distinct")
    if not re.fullmatch(r"[a-f0-9]{40}",a.libaudition_commit):
        raise ValueError("invalid libaudition commit")
    if a.upstream_commit==a.dev_commit:
        raise ValueError("upstream and dev must differ")
    root=Path(__file__).resolve().parents[2]
    oracle_path=a.fixtures/"ground_truth.json"
    oracle=json.loads(oracle_path.read_text())
    if any(oracle.get(k) != v for k, v in FIXTURE_GEOMETRY.items()):
        raise ValueError("oracle does not match fixed native runner geometry")
    roles={}
    for role, repo in (("upstream","introlab/odas"),("dev","ARDev1161/odas")):
        exe=getattr(a,role+"_runner").resolve()
        lib=getattr(a,role+"_libodas").resolve()
        commit=getattr(a,role+"_commit")
        if not re.fullmatch(r"[a-f0-9]{40}",commit):
            raise ValueError("invalid ODAS commit SHA")
        linked_library(exe,lib)
        roles[role]={"runner":exe,"libodas":lib,"commit":commit,"repository":repo,
                     "runner_binary_sha256":sha256(exe),"odas_binary_sha256":sha256(lib)}
    a.output.mkdir(parents=True,exist_ok=False)
    report={"schema":"libaudition.native-spatial-ab.v1",
            "host":{"system":platform.system(),"machine":platform.machine()},
            "libaudition_commit":a.libaudition_commit,
            "runner_source_sha256":sha256(root/"tests/integration/offline_pipeline_runner.cpp"),
            "repetitions":a.repeat,"timing_method":"GNU time %U + %S; %e; %M (KiB)","profiles":{},"roles":{
                k:{field:v[field] for field in ("commit","repository","runner_binary_sha256","odas_binary_sha256")}
                for k,v in roles.items()},
            "disclaimer":"Actual ODAS replay of analytic fixtures. Not real speech, hardware, or SSS quality acceptance."}
    for profile in a.profiles:
        flags=["--horizontal-sources"] if profile=="horizontal" else []
        if a.trace_sss: flags.append("--trace-sss")
        config={"libaudition_commit_sha":a.libaudition_commit,"runner_source_sha256":report["runner_source_sha256"],
                "hop_samples":128,"frame_samples":256,**FIXTURE_GEOMETRY,
                "runner_flags":flags,"profile":profile,"seed_policy":"ODAS defaults; no forced random seed; fixture deterministic",
                "sss_enabled":True}
        report["profiles"][profile]={}
        for case, reference in oracle["scenes"].items():
            wav=a.fixtures/reference["file"]
            rows=[]
            for n in range(a.repeat):
                comparison={}
                for role in (("upstream","dev") if n%2==0 else ("dev","upstream")):
                    arm=roles[role]
                    directory=a.output/profile/case/str(n)/role
                    runtime=run_native(arm["runner"],wav,directory,flags,a.time_tool)
                    result=manifest_for_replay(wav,oracle_path,case,directory/"observations.csv",
                         directory/"summary.json",config,odas_repository=arm["repository"],odas_commit_sha=arm["commit"])
                    result.update(runtime=runtime,runner_binary_sha256=arm["runner_binary_sha256"],
                                  odas_binary_sha256=arm["odas_binary_sha256"])
                    (directory/"measured.json").write_text(json.dumps(result,indent=2,sort_keys=True,allow_nan=False)+"\n")
                    comparison[role]=result
                pair=compare(comparison["upstream"],comparison["dev"])
                (a.output/profile/case/str(n)/"paired.json").write_text(json.dumps(pair,indent=2,sort_keys=True,allow_nan=False)+"\n")
                rows.append({"measurement":comparison,"status":pair["status"],"regressions":pair["regressions"]})
            summary={}
            for role in roles:
                runs=[r["measurement"][role] for r in rows]
                # Keep each native trace hash and measured field; let
                # consumers check run-to-run repeatability instead of
                # averaging categorical missing quality values.
                summaries=[]
                for run in runs:
                    summaries.append({k:run[k] for k in ("ssl","sst","sss","trace_counts","runtime","separated_frames","observation_sha256","summary_sha256")})
                summary[role]={"samples":summaries, "median_cpu_s":statistics.median(x["runtime"]["cpu_s"] for x in runs),
                               "median_peak_rss_kib":statistics.median(x["runtime"]["peak_rss_kib"] for x in runs)}
            report["profiles"][profile][case]={"identity":pair["identity"],"configuration":config,
                                                "roles":summary,"status":"INCOMPLETE" if any(r["status"]=="INCOMPLETE" for r in rows) else "MEASURED",
                                                "regressions_by_repeat":[r["regressions"] for r in rows]}
            print(profile,case,summary["upstream"]["median_cpu_s"],summary["dev"]["median_cpu_s"],flush=True)
            (a.output/"report.json").write_text(json.dumps(report,indent=2,sort_keys=True,allow_nan=False)+"\n")

if __name__=="__main__": main()
