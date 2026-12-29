#!/usr/bin/env python3
"""Measured SSL/SST manifests from the native offline integration trace.

The input oracle is libaudition.spatial-fixture.v1 (analytic far-field).
This scores geometric localization and tracking, not perceptual quality.
No SSS metrics are inferred from the count of separated PCM frames.
"""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
import math
import re
from pathlib import Path
import statistics
import wave

from acoustix_spatial_paired_ab import compare


def ratio(n, d):
    return n / d if d else None


def sha256(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def angle(bearing, observation):
    a = math.radians(bearing)
    dot = math.cos(a) * observation["x"] + math.sin(a) * observation["y"]
    norm = math.sqrt(sum(observation[k]**2 for k in ("x", "y", "z")))
    return math.degrees(math.acos(max(-1.0, min(1.0, dot / norm))))


def azimuth_error(bearing, observation):
    estimate = math.degrees(math.atan2(observation["y"], observation["x"]))
    return abs((estimate - bearing + 180) % 360 - 180)


def match(references, detections, threshold):
    """Maximize matched sources, then minimize total spherical error.

    A bitmask DP over oracle identities, not detector identities, allows
    two close candidates to be matched one-to-one without a greedy bias.
    Ties use the lexicographic index assignment for deterministic identity.
    """
    if len(references) > 8:
        raise ValueError("oracle exceeds eight simultaneous reference sources")
    # mask -> (total angle, tuple of (reference, detection, spherical angle))
    states = {0: (0.0, ())}
    for j, detection in enumerate(detections):
        costs = [angle(a, detection) for _, a in references]
        updated = states.copy()
        for mask, (cost, pairs) in states.items():
            for i, error in enumerate(costs):
                if mask & (1 << i) or error > threshold:
                    continue
                next_mask = mask | (1 << i)
                candidate = cost + error, tuple(sorted((*pairs, (i, j, error))))
                if next_mask not in updated or candidate < updated[next_mask]:
                    updated[next_mask] = candidate
        states = updated
    return list(min(states.items(), key=lambda entry: (-entry[0].bit_count(), entry[1]))[1][1])


def global_identity_matches(counts, source_ids):
    """Maximum global one-to-one reference/track association (IDTP)."""
    if len(source_ids) > 8:
        raise ValueError("identity scoring supports at most eight oracle sources")
    tracks = sorted({track for _, track in counts})
    states = {0: 0}
    for track in tracks:
        updated = states.copy()
        for mask, total in states.items():
            for i, source in enumerate(source_ids):
                count = counts.get((source, track), 0)
                if count and not mask & (1 << i):
                    m = mask | (1 << i)
                    updated[m] = max(updated.get(m, 0), total + count)
        states = updated
    return max(states.values())


def score(sources, observations, frames, fs, hop_samples, threshold_deg):
    if any(type(x) is not int or x <= 0 for x in (frames, fs, hop_samples)) or frames % hop_samples:
        raise ValueError("invalid full-hop sample clock")
    if not math.isfinite(threshold_deg) or not 0 < threshold_deg < 90:
        raise ValueError("threshold must be between zero and 90 degrees")
    ids = [s["id"] for s in sources]
    if len(ids) != len(set(ids)) or len(ids) > 8:
        raise ValueError("invalid oracle identities")
    for s in sources:
        vals = [s[k] for k in ("start_s", "end_s", "azimuth_start_deg", "azimuth_end_deg")]
        if not all(type(v) in (int, float) and math.isfinite(v) for v in vals) or not 0 <= vals[0] < vals[1] <= frames/fs:
            raise ValueError("invalid oracle source interval or bearing")
    by_hop = defaultdict(lambda: defaultdict(list))
    track_hop_ids = set()
    seen_tracks = set()
    for o in observations:
        hop, kind, ident = o["hop"], o["kind"], o["id"]
        if type(hop) is not int or not 0 <= hop < frames//hop_samples or kind not in ("proposal", "track"):
            raise ValueError("invalid native hop or observation kind")
        if type(ident) is not int:
            raise ValueError("invalid native observation identity")
        coords = [o[k] for k in ("x", "y", "z")]
        if not all(type(v) in (float, int) and math.isfinite(v) for v in coords) or not 0.98 <= math.sqrt(sum(v*v for v in coords)) <= 1.02:
            raise ValueError("non-unit native direction")
        activity = o["activity"]
        if not math.isfinite(activity) or not 0 <= activity <= 1.000001:
            raise ValueError("invalid activity")
        if kind == "track":
            if (hop, ident) in track_hop_ids:
                raise ValueError("duplicate track ID in a hop")
            track_hop_ids.add((hop, ident))
            seen_tracks.add(ident)
        by_hop[hop][kind].append(o)
    totals = Counter()
    az_errors = []
    matched_counts = Counter()
    previous_id = {}
    first_match = {}
    for hop in range(frames//hop_samples):
        t = (hop * hop_samples + hop_samples/2) / fs
        active = []
        for s in sources:
            if s["start_s"] <= t < s["end_s"]:
                frac = (t-s["start_s"])/(s["end_s"]-s["start_s"])
                active.append((s["id"], s["azimuth_start_deg"] + frac*(s["azimuth_end_deg"]-s["azimuth_start_deg"])))
        active.sort()
        totals["reference"] += len(active)
        for kind in ("proposal", "track"):
            detections = sorted(by_hop[hop][kind], key=lambda d: (d["id"], d["x"], d["y"], d["z"]))
            pairs = match(active, detections, threshold_deg)
            totals[kind] += len(detections)
            totals[kind+"_matched"] += len(pairs)
            for i, j, _ in pairs:
                ref, bearing = active[i]
                d = detections[j]
                if kind == "proposal":
                    az_errors.append(azimuth_error(bearing, d))
                else:
                    track = d["id"]
                    matched_counts[ref, track] += 1
                    if ref in previous_id and previous_id[ref] != track:
                        totals["switches"] += 1
                    previous_id[ref] = track
                    first_match.setdefault(ref, t)
    ref_count = totals["reference"]
    az_errors.sort()
    p90 = az_errors[math.ceil(.9 * len(az_errors))-1] if az_errors else None
    birth = None
    if sources and len(first_match) == len(sources):
        birth = statistics.mean(max(0., first_match[s["id"]]-s["start_s"])*1000 for s in sources)
    return {
        "ssl": {
            "candidate_recall": ratio(totals["proposal_matched"], ref_count),
            "candidate_precision": ratio(totals["proposal_matched"], totals["proposal"]),
            "azimuth_median_deg": statistics.median(az_errors) if az_errors else None,
            "azimuth_p90_deg": p90,
            "false_candidates_per_second": (totals["proposal"]-totals["proposal_matched"])/(frames/fs),
        },
        "sst": {
            "source_recall": ratio(totals["track_matched"], ref_count),
            "source_precision": ratio(totals["track_matched"], totals["track"]),
            "idf1": ratio(2*global_identity_matches(matched_counts, ids), ref_count+totals["track"]),
            "id_switches": totals["switches"],
            "false_tracks": len(seen_tracks - {track for _, track in matched_counts}),
            "birth_latency_ms": birth,
            # Cannot distinguish a quiet/retired track from a wrongly
            # persistent ID without an explicit association/expiry trace.
            "retirement_latency_ms": None,
        },
        "sss": {},
        "trace_counts": dict(totals),
    }


def manifest_for_replay(wav_path, oracle_path, case, observation_path, summary_path,
                        configuration, *, odas_repository, odas_commit_sha, threshold_deg=45.):
    if not isinstance(odas_commit_sha, str) or not re.fullmatch(r"[0-9a-f]{40}", odas_commit_sha):
        raise ValueError("invalid ODAS commit SHA")
    if not isinstance(odas_repository, str) or not odas_repository.strip():
        raise ValueError("invalid ODAS repository")
    oracle = json.loads(Path(oracle_path).read_text())
    summary = json.loads(Path(summary_path).read_text())
    if oracle.get("schema") != "libaudition.spatial-fixture.v1" or summary.get("schema") != "libaudition.offline-integration.v1":
        raise ValueError("unsupported oracle or native trace summary")
    reference = oracle["scenes"][case]
    input_hash = sha256(wav_path)
    with wave.open(str(wav_path), "rb") as wav:
        fs, frames, channels = wav.getframerate(), wav.getnframes(), wav.getnchannels()
    hop = configuration["hop_samples"]
    if reference["sha256"] != input_hash or reference["frames"] != frames or reference["file"] != Path(wav_path).name:
        raise ValueError("WAV differs from frozen oracle")
    if fs != oracle["sample_rate_hz"] or channels != oracle["channels"] or summary["sample_rate_hz"] != fs or summary["input_frames"] != frames:
        raise ValueError("WAV/trace sample-clock mismatch")
    if type(hop) is not int or hop <= 0 or frames % hop or summary["hops"] != frames//hop or summary["recorder_drops"] != 0:
        raise ValueError("incomplete or dropped native trace")
    if configuration["microphone_channels"] != oracle["microphone_channels"] or configuration["microphones_m"] != oracle["microphones_m"] or configuration["speed_of_sound_mps"] != oracle["speed_of_sound_mps"]:
        raise ValueError("configuration geometry differs from oracle")
    with Path(observation_path).open(newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != ["hop","kind","id","x","y","z","activity"]:
            raise ValueError("unexpected native trace columns")
        observations = [dict(hop=int(r["hop"]),kind=r["kind"],id=int(r["id"]),
                             **{k:float(r[k]) for k in ("x","y","z","activity")}) for r in reader]
    counts = Counter(r["kind"] for r in observations)
    if counts["proposal"] != summary["potential_observations"] or counts["track"] != summary["track_observations"]:
        raise ValueError("trace/summary observation count mismatch")
    signed_config = {**configuration, "threshold_deg": threshold_deg}
    config_hash = hashlib.sha256(json.dumps(signed_config,sort_keys=True,separators=(",",":"), allow_nan=False).encode()).hexdigest()
    result = {
        "schema":"libaudition.native-spatial-measurement.v1",
        "case_id":case, "input_wav_sha256":input_hash, "input_frames":frames,
        "sample_rate_hz":fs, "oracle_sha256":sha256(oracle_path), "configuration_sha256":config_hash,
        "odas_repository":odas_repository, "odas_commit_sha":odas_commit_sha,
        "observation_sha256":sha256(observation_path), "summary_sha256":sha256(summary_path),
        "configuration":signed_config,
        **score(reference["sources"],observations,frames,fs,hop,threshold_deg),
        "separated_frames":summary["separated_frames"],
        "note":"Synthetic geometry and trace identity metrics only; separation quality and retirement latency not measured."
    }
    # The existing A/B validator checks ranges and finite measurements.
    compare(result, result)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ("wav","oracle","observations","summary","config","output"):
        p.add_argument("--"+name,type=Path,required=True)
    p.add_argument("--case",required=True)
    p.add_argument("--odas-repository",required=True)
    p.add_argument("--odas-commit-sha",required=True)
    p.add_argument("--threshold-deg",type=float,default=45.)
    a=p.parse_args()
    result=manifest_for_replay(a.wav,a.oracle,a.case,a.observations,a.summary,
                               json.loads(a.config.read_text()),odas_repository=a.odas_repository,
                               odas_commit_sha=a.odas_commit_sha,threshold_deg=a.threshold_deg)
    a.output.write_text(json.dumps(result,indent=2,sort_keys=True,allow_nan=False)+"\n")

if __name__=="__main__": main()
