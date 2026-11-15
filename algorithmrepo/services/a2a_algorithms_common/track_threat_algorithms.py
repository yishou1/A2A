"""Track-threat algorithm package functions for the A2A algorithm library."""
from __future__ import annotations

import hashlib
import json
import math
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence

import numpy as np

from .m20_fused_onnx import MAX_NODES, M20FusedOnnxBundle, temporal_history, track_type_name, validate_tracks

try:
    import torch
except ImportError:  # pragma: no cover
    torch = None  # type: ignore[assignment]


EARTH_RADIUS_M = 6_371_000.0
OBJECT_TYPES = ("aircraft", "ship", "uav", "unknown")
GRAPH_RELATION_CHECKPOINT = (
    Path(__file__).resolve().parents[2]
    / "models/checkpoints/graph_relation_gnn_s.safetensors"
)
GRAPH_RELATION_METADATA = GRAPH_RELATION_CHECKPOINT.with_suffix(".metadata.json")
M20_FUSED_ONNX_BUNDLE = Path(__file__).resolve().parents[2] / "examples/graph_relation_reasoner/2.0.0/model_bundle"


def target_type_classifier(inputs: dict, _params: dict) -> dict:
    observations = list(inputs.get("observations") or inputs.get("detections") or inputs.get("tracks") or [])
    if not observations:
        raise ValueError("observations, detections, or tracks is required")
    classifications = []
    for index, observation in enumerate(observations):
        object_type = _normalize_object_type(observation.get("object_type"))
        confidence = _clamp(float(observation.get("confidence", 0.75)), 0.0, 1.0)
        speed = float(observation.get("speed", 0.0) or 0.0)
        alt = float(observation.get("alt", 0.0) or 0.0)
        type_scores = _type_scores(object_type, confidence, speed, alt)
        best_type = max(type_scores, key=type_scores.get)
        classifications.append(
            {
                "item_id": str(observation.get("detection_id") or observation.get("track_id") or f"obs-{index+1:03d}"),
                "object_type": best_type,
                "confidence": round(type_scores[best_type], 4),
                "type_scores": type_scores,
                "evidence": [
                    f"输入类型为 {object_type}",
                    f"速度 {round(speed, 2)} m/s，高度 {round(alt, 2)} m",
                    "该算法用于结构化目标类型补全，不做真实敌我识别。",
                ],
            }
        )
    return {
        "schema_version": "target_type_classifier/v1",
        "classifications": classifications,
    }


def trajectory_predictor(inputs: dict, params: dict) -> dict:
    tracks = list(inputs.get("tracks") or [])
    if not tracks:
        raise ValueError("tracks is required")
    horizons = [int(value) for value in params.get("horizons_s") or inputs.get("horizons_s") or [10, 20, 30, 60]]
    model_summary = _model_summary()
    predictions = []
    for track in tracks:
        object_type = _normalize_object_type(track.get("object_type"))
        effective_type = _effective_bundle_object_type(object_type, track, model_summary)
        model_status = _model_status_for(effective_type, model_summary)
        baseline_model = "IMM" if object_type in {"aircraft", "uav", "unknown"} else "CV"
        inference = _run_st_gnn_prediction(track, object_type, horizons, model_summary)
        if inference["used"]:
            model_family = "st_gnn"
            predicted_path = inference["predicted_path"]
            fallback_used = False
            fallback_reason = ""
            latency_ms = inference["latency_ms"]
            model_version = _model_version_for(effective_type, model_summary)
        else:
            model_family = "physics_baseline"
            predicted_path = [_predict_point(track, horizon) for horizon in horizons]
            fallback_used = True
            fallback_reason = inference["reason"]
            latency_ms = 0.0
            model_version = "physics_baseline_v1"
            model_status = "physics_fallback"
        predictions.append(
            {
                "track_id": str(track.get("track_id") or track.get("detection_id") or "track-unknown"),
                "object_type": object_type,
                "model_family": model_family,
                "model_version": model_version,
                "model_status": model_status,
                "baseline_model": baseline_model,
                "fallback_used": fallback_used,
                "fallback_reason": fallback_reason,
                "predicted_path": predicted_path,
                "inference_latency_ms": latency_ms,
                "model_runtime": {
                    "backend": "torchscript" if inference["used"] else "physics_baseline",
                    "used": bool(inference["used"]),
                    "fallback": not bool(inference["used"]),
                    "reason": inference["reason"],
                },
                "safety_boundary": "Simulation trajectory prediction only; no weapon control or engagement decision.",
            }
        )
    return {
        "schema_version": "trajectory_predictor/v1",
        "predictions": predictions,
        "model_summary": model_summary,
    }


def multimodal_feature_fuser(inputs: dict, _params: dict) -> dict:
    detections = list(inputs.get("detections") or [])
    tracks = list(inputs.get("tracks") or [])
    scene = dict(inputs.get("scene") or {})
    protected_assets = list(scene.get("protected_assets") or inputs.get("protected_assets") or [])
    feature_vectors = []
    for track in tracks or detections:
        speed = float(track.get("speed", 0.0) or 0.0)
        confidence = _clamp(float(track.get("confidence", 0.75)), 0.0, 1.0)
        feature_vectors.append(
            {
                "item_id": str(track.get("track_id") or track.get("detection_id") or "item-unknown"),
                "object_type": _normalize_object_type(track.get("object_type")),
                "numeric_features": {
                    "speed_mps": speed,
                    "heading_sin": round(math.sin(math.radians(float(track.get("heading", 0.0) or 0.0))), 6),
                    "heading_cos": round(math.cos(math.radians(float(track.get("heading", 0.0) or 0.0))), 6),
                    "alt_m": float(track.get("alt", 0.0) or 0.0),
                    "confidence": confidence,
                    "protected_asset_count": len(protected_assets),
                },
            }
        )
    return {
        "schema_version": "multimodal_feature_fuser/v1",
        "feature_version": "track_threat_features_v1",
        "feature_vectors": feature_vectors,
        "counts": {
            "detections": len(detections),
            "tracks": len(tracks),
            "protected_assets": len(protected_assets),
        },
        "warnings": [],
    }


def track_state_updater(inputs: dict, _params: dict) -> dict:
    detections = list(inputs.get("detections") or [])
    existing_tracks = list(inputs.get("existing_tracks") or [])
    if not detections and not existing_tracks:
        raise ValueError("detections or existing_tracks is required")
    tracks = [dict(track) for track in existing_tracks]
    updates = []
    for detection in detections:
        matched = _match_track(detection, tracks)
        if matched is None:
            track = _track_from_detection(detection)
            tracks.append(track)
            update_type = "created"
        else:
            track = _update_track(matched, detection)
            update_type = "updated"
        updates.append({"track_id": track["track_id"], "update_type": update_type})
    return {
        "schema_version": "track_state_updater/v1",
        "tracks": tracks,
        "updates": updates,
        "summary": {
            "updated_count": len(updates),
            "active_track_count": len(tracks),
        },
    }


def graph_relation_reasoner(inputs: dict, params: dict) -> dict:
    """The deployed M20 contract is temporal GRU-GNN, never the legacy single frame."""
    tracks = validate_tracks(inputs)
    threshold = params.get("relation_threshold", 0.5)
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0.0 < threshold < 1.0:
        raise ValueError("relation_threshold must be a finite number between 0 and 1")
    if params.get("model_variant", "m20_fused_onnx_v6") not in {"m20_fused_onnx_v6", "m20_fused_onnx", "2.0.0"}:
        raise ValueError("M20 2.0.0 supports only the temporal GRU-GNN model variant")
    return _graph_relation_reasoner_m20_fused(tracks, float(threshold))


def graph_relation_reasoner_single_frame(inputs: dict, params: dict) -> dict:
    """Historical offline implementation; not exposed by the mounted HTTP service."""
    tracks = list(inputs.get("tracks") or [])
    if not tracks:
        raise ValueError("tracks is required")
    threshold = float(params.get("relation_threshold", 0.5))
    if threshold <= 0.0 or threshold >= 1.0:
        raise ValueError("relation_threshold must be between 0 and 1")

    model = _load_graph_relation_model()
    node_inputs, edge_inputs, node_mask = _graph_relation_tensors(tracks)
    with torch.inference_mode():
        probabilities = torch.sigmoid(
            model(node_inputs, edge_inputs, node_mask)
        )[0].cpu().numpy()

    relations = []
    for i, left in enumerate(tracks):
        for j, right in enumerate(tracks[i + 1 :], start=i + 1):
            probability = float(probabilities[i, j])
            if probability < threshold:
                continue
            distance = haversine_m(float(left["lat"]), float(left["lon"]), float(right["lat"]), float(right["lon"]))
            heading_delta = heading_difference(float(left.get("heading", 0.0)), float(right.get("heading", 0.0)))
            speed_delta = abs(float(left.get("speed", 0.0) or 0.0) - float(right.get("speed", 0.0) or 0.0))
            relations.append(
                {
                    "source_track_id": str(left.get("track_id") or left.get("detection_id")),
                    "target_track_id": str(right.get("track_id") or right.get("detection_id")),
                    "distance_m": round(distance, 3),
                    "heading_delta_deg": round(heading_delta, 3),
                    "speed_delta_mps": round(speed_delta, 3),
                    "relation_score": round(probability, 6),
                    "relation_type": "formation_membership",
                }
            )
    groups = _connected_groups(tracks, relations)
    metadata = _graph_relation_metadata()
    return {
        "schema_version": "graph_relation_reasoner/v2",
        "relations": relations,
        "groups": groups,
        "graph_summary": {
            "node_count": len(tracks),
            "edge_count": len(relations),
            "group_count": len(groups),
            "relation_threshold": threshold,
            "message_passing_layers": metadata["architecture"]["message_passing_layers"],
        },
        "model": {
            "model_id": metadata["model_id"],
            "model_version": metadata["model_version"],
            "model_family": metadata["model_family"],
            "compute_profile": metadata["compute_profile"],
            "artifact_sha256": metadata["artifact_sha256"],
        },
    }


def _graph_relation_reasoner_m20_fused(tracks: list[dict], threshold: float) -> dict:
    bundle = _load_m20_fused_onnx_bundle()
    routed: dict[str, list[dict]] = {domain: [] for domain in ("aircraft", "uav", "ship", "ground_vehicle")}
    routing = []
    for track in tracks:
        type_name = track_type_name(track)
        decision = bundle.route(type_name)
        track_id = str(track.get("track_id") or track.get("detection_id") or "track-unknown")
        routing.append({"track_id": track_id, "type_name": type_name, **decision})
        domain = decision["domain"]
        # The temporal model was trained with at least six valid observations.
        # A caller receives an explicit decline rather than a fabricated score.
        if domain and len(temporal_history(track)) >= 6:
            if len(routed[str(domain)]) < MAX_NODES:
                routed[str(domain)].append(track)
            else:
                routing[-1]["domain"] = None
                routing[-1]["reason"] = "expert_node_capacity_exceeded"
        elif domain:
            routing[-1]["domain"] = None
            routing[-1]["reason"] = "insufficient_history_points"

    relations: list[dict] = []
    groups: list[dict] = []
    for domain, domain_tracks in routed.items():
        if len(domain_tracks) < 2:
            continue
        probabilities, selected = bundle.score(domain, domain_tracks)
        domain_relations: list[dict] = []
        for left_index, left in enumerate(selected):
            for right_index, right in enumerate(selected[left_index + 1 :], start=left_index + 1):
                probability = float(probabilities[0, left_index, right_index])
                if probability < threshold:
                    continue
                domain_relations.append(_relation_row(left, right, probability, domain))
        relations.extend(domain_relations)
        domain_groups = _connected_groups(selected, domain_relations)
        for group in domain_groups:
            group["group_id"] = f"m20-{domain}-{len(groups) + 1:03d}"
            group["group_type"] = _group_type_for_domain(domain)
            member_ids = set(group["member_track_ids"])
            scores = [row["relation_score"] for row in domain_relations
                      if row["source_track_id"] in member_ids and row["target_track_id"] in member_ids]
            group["cohesion_score"] = round(sum(scores) / len(scores), 6)
            group["evidence"] = [
                "多帧时空图专家模型判定成员关系边超过阈值，关系连通分量形成群体候选。",
                f"专家域：{domain}；关系阈值：{threshold:.2f}。",
            ]
            groups.append(group)
    manifest_hash = bundle.manifest_sha256
    return {
        "schema_version": "graph_relation_reasoner/v3",
        "relations": relations,
        "groups": groups,
        "routing": routing,
        "graph_summary": {
            "node_count": len(tracks),
            "edge_count": len(relations),
            "group_count": len(groups),
            "relation_threshold": threshold,
            "model_variant": "m20_fused_onnx_v6",
            "routed_node_count": sum(len(items) for items in routed.values()),
        },
        "model": {
            "model_id": "graph_relation_reasoner",
            "model_version": "2.0.0",
            "model_family": "type_name_routed_temporal_gru_gnn_onnx",
            "compute_profile": "small_cpu_onnx",
            "artifact_sha256": manifest_hash,
        },
        "safety_boundary": "Situation-awareness group relation analysis only; no weapon control or engagement decision.",
    }


def _relation_row(left: dict, right: dict, probability: float, domain: str) -> dict:
    distance = haversine_m(float(left["lat"]), float(left["lon"]), float(right["lat"]), float(right["lon"]))
    heading_delta = heading_difference(float(left.get("heading", 0.0)), float(right.get("heading", 0.0)))
    speed_delta = abs(float(left.get("speed", 0.0) or 0.0) - float(right.get("speed", 0.0) or 0.0))
    return {
        "source_track_id": str(left.get("track_id") or left.get("detection_id")),
        "target_track_id": str(right.get("track_id") or right.get("detection_id")),
        "distance_m": round(distance, 3),
        "heading_delta_deg": round(heading_delta, 3),
        "speed_delta_mps": round(speed_delta, 3),
        "relation_score": round(probability, 6),
        "relation_type": "formation_membership",
        "expert_domain": domain,
    }


def _group_type_for_domain(domain: str) -> str:
    if domain in {"aircraft", "uav"}:
        return "air_formation"
    if domain == "ship":
        return "surface_group"
    return "ground_group"


@lru_cache(maxsize=1)
def _load_m20_fused_onnx_bundle() -> M20FusedOnnxBundle:
    if not M20_FUSED_ONNX_BUNDLE.is_dir():
        raise FileNotFoundError(f"M20 fused ONNX bundle not found: {M20_FUSED_ONNX_BUNDLE}")
    return M20FusedOnnxBundle(M20_FUSED_ONNX_BUNDLE)


def graph_relation_model_loaded() -> bool:
    # Readiness must check the model actually served, not the old safetensors file.
    try:
        _load_m20_fused_onnx_bundle()
        return True
    except Exception:
        return False


@lru_cache(maxsize=1)
def _graph_relation_metadata() -> dict:
    if not GRAPH_RELATION_CHECKPOINT.is_file():
        raise FileNotFoundError(
            f"trained graph relation checkpoint not found: {GRAPH_RELATION_CHECKPOINT}"
        )
    metadata = json.loads(GRAPH_RELATION_METADATA.read_text(encoding="utf-8"))
    actual_hash = _sha256(GRAPH_RELATION_CHECKPOINT)
    if metadata.get("artifact_sha256") != actual_hash:
        raise ValueError("graph relation checkpoint SHA256 does not match metadata")
    return metadata


@lru_cache(maxsize=1)
def _load_graph_relation_model():
    if torch is None:
        raise RuntimeError("PyTorch is required for graph relation inference")
    from safetensors.torch import load_file

    from agent.inference.models.graph_relation_gnn import DenseGraphRelationGNN

    metadata = _graph_relation_metadata()
    architecture = metadata["architecture"]
    model = DenseGraphRelationGNN(
        node_features=int(architecture["node_feature_count"]),
        edge_features=int(architecture["edge_feature_count"]),
        hidden_size=int(architecture["hidden_size"]),
        message_layers=int(architecture["message_passing_layers"]),
    )
    model.load_state_dict(
        load_file(str(GRAPH_RELATION_CHECKPOINT), device="cpu"), strict=True
    )
    return model.eval()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _graph_relation_tensors(tracks: list[dict]):
    if torch is None:
        raise RuntimeError("PyTorch is required for graph relation inference")
    count = len(tracks)
    mean_lat = sum(float(track["lat"]) for track in tracks) / count
    mean_lon = sum(float(track["lon"]) for track in tracks) / count
    longitude_scale = 111_320.0 * max(math.cos(math.radians(mean_lat)), 0.1)
    type_codes = {"aircraft": 0.0, "ship": 0.5, "uav": 1.0, "unknown": 0.5}
    rows: list[list[float]] = []
    headings: list[float] = []
    speeds: list[float] = []
    object_types: list[str] = []
    for track in tracks:
        x = (float(track["lon"]) - mean_lon) * longitude_scale / 20_000.0
        y = (float(track["lat"]) - mean_lat) * 111_320.0 / 20_000.0
        speed = max(0.0, min(float(track.get("speed", 0.0) or 0.0) / 350.0, 1.2))
        heading = math.radians(float(track.get("heading", 0.0) or 0.0))
        altitude = max(0.0, min(float(track.get("alt", 0.0) or 0.0) / 10_000.0, 1.2))
        confidence = max(0.0, min(float(track.get("confidence", 0.8) or 0.8), 1.0))
        object_type = _normalize_object_type(track.get("object_type"))
        type_code = type_codes[object_type]
        rows.append(
            [x, y, speed, math.sin(heading), math.cos(heading), altitude, 0.8 * confidence + 0.2 * type_code]
        )
        headings.append(heading)
        speeds.append(speed)
        object_types.append(object_type)

    edge_rows = np.zeros((count, count, 6), dtype=np.float32)
    for left in range(count):
        for right in range(count):
            dx = rows[right][0] - rows[left][0]
            dy = rows[right][1] - rows[left][1]
            heading_delta = abs(
                (headings[left] - headings[right] + math.pi) % (2.0 * math.pi) - math.pi
            )
            edge_rows[left, right] = [
                dx,
                dy,
                math.sqrt(dx * dx + dy * dy),
                math.cos(heading_delta),
                abs(speeds[left] - speeds[right]),
                float(object_types[left] == object_types[right]),
            ]
    return (
        torch.tensor([rows], dtype=torch.float32),
        torch.from_numpy(edge_rows).unsqueeze(0),
        torch.ones(1, count, dtype=torch.bool),
    )


@lru_cache(maxsize=1)
def _model_summary() -> dict:
    root = Path(__file__).resolve().parents[2]
    aircraft_dir = root / "models/track_threat/st_gnn_aircraft_kaggle_v1_candidate"
    ship_dir = root / "models/track_threat/st_gnn_ship_kaggle_v1"
    return {
        "aircraft_model_available": aircraft_dir.exists(),
        "ship_model_available": ship_dir.exists(),
        "aircraft_release_status": "candidate_ade_gate_pending" if aircraft_dir.exists() else "unavailable",
        "ship_release_status": "gate_passed" if ship_dir.exists() else "unavailable",
    }


def _effective_bundle_object_type(object_type: str, track: dict, summary: dict) -> str:
    if object_type == "ship" and summary.get("ship_model_available"):
        return "ship"
    if object_type == "aircraft" and summary.get("aircraft_model_available"):
        return "aircraft"
    alt = float(track.get("alt", 0.0) or 0.0)
    speed = float(track.get("speed", 0.0) or 0.0)
    if object_type == "unknown" and alt <= 50.0 and 0.1 <= speed <= 30.0 and summary.get("ship_model_available"):
        return "ship"
    if summary.get("aircraft_model_available"):
        return "aircraft"
    if summary.get("ship_model_available"):
        return "ship"
    return object_type


def _interpolate_model_horizon(
    target_horizon: int,
    model_horizons: Sequence[int],
    prediction_row: Any,
    log_sigma_row: Any,
    track: dict,
    sigma_scale: float,
) -> tuple[float, float, float]:
    horizon_to_index = {int(h): idx for idx, h in enumerate(model_horizons)}
    if target_horizon in horizon_to_index:
        idx = horizon_to_index[target_horizon]
        east_m = float(prediction_row[idx, 0].item())
        north_m = float(prediction_row[idx, 1].item())
        sigma_e = math.exp(float(log_sigma_row[idx, 0].item())) * sigma_scale
        sigma_n = math.exp(float(log_sigma_row[idx, 1].item())) * sigma_scale
        return east_m, north_m, math.sqrt(sigma_e * sigma_e + sigma_n * sigma_n)

    sorted_pairs = sorted((int(h), idx) for idx, h in enumerate(model_horizons))
    first_h, first_idx = sorted_pairs[0]
    last_h, last_idx = sorted_pairs[-1]

    if target_horizon < first_h:
        ratio = float(target_horizon) / max(float(first_h), 1.0)
        base_target = _physics_offset(track, target_horizon)
        base_first = _physics_offset(track, first_h)
        res_east = float(prediction_row[first_idx, 0].item()) - base_first[0]
        res_north = float(prediction_row[first_idx, 1].item()) - base_first[1]
        east_m = base_target[0] + res_east * ratio
        north_m = base_target[1] + res_north * ratio
        sigma_e = math.exp(float(log_sigma_row[first_idx, 0].item())) * sigma_scale * math.sqrt(max(ratio, 0.05))
        sigma_n = math.exp(float(log_sigma_row[first_idx, 1].item())) * sigma_scale * math.sqrt(max(ratio, 0.05))
        return east_m, north_m, math.sqrt(sigma_e * sigma_e + sigma_n * sigma_n)

    if target_horizon > last_h:
        ratio = float(target_horizon) / max(float(last_h), 1.0)
        base_target = _physics_offset(track, target_horizon)
        base_last = _physics_offset(track, last_h)
        res_east = float(prediction_row[last_idx, 0].item()) - base_last[0]
        res_north = float(prediction_row[last_idx, 1].item()) - base_last[1]
        east_m = base_target[0] + res_east * ratio
        north_m = base_target[1] + res_north * ratio
        sigma_e = math.exp(float(log_sigma_row[last_idx, 0].item())) * sigma_scale * ratio
        sigma_n = math.exp(float(log_sigma_row[last_idx, 1].item())) * sigma_scale * ratio
        return east_m, north_m, math.sqrt(sigma_e * sigma_e + sigma_n * sigma_n)

    for (h_low, idx_low), (h_high, idx_high) in zip(sorted_pairs[:-1], sorted_pairs[1:]):
        if h_low <= target_horizon <= h_high:
            alpha = float(target_horizon - h_low) / max(float(h_high - h_low), 1.0)
            east_low = float(prediction_row[idx_low, 0].item())
            north_low = float(prediction_row[idx_low, 1].item())
            east_high = float(prediction_row[idx_high, 0].item())
            north_high = float(prediction_row[idx_high, 1].item())
            east_m = (1.0 - alpha) * east_low + alpha * east_high
            north_m = (1.0 - alpha) * north_low + alpha * north_high
            sigma_low = math.hypot(
                math.exp(float(log_sigma_row[idx_low, 0].item())) * sigma_scale,
                math.exp(float(log_sigma_row[idx_low, 1].item())) * sigma_scale,
            )
            sigma_high = math.hypot(
                math.exp(float(log_sigma_row[idx_high, 0].item())) * sigma_scale,
                math.exp(float(log_sigma_row[idx_high, 1].item())) * sigma_scale,
            )
            return east_m, north_m, (1.0 - alpha) * sigma_low + alpha * sigma_high

    return 0.0, 0.0, 50.0


def _run_st_gnn_prediction(track: dict, object_type: str, requested_horizons: Sequence[int], summary: dict) -> dict:
    start = time.perf_counter()
    if torch is None:
        return _model_not_used("PyTorch is not installed")
    effective_type = _effective_bundle_object_type(object_type, track, summary)
    bundle_dir = _bundle_dir_for(effective_type, summary)
    if bundle_dir is None:
        return _model_not_used("no frozen ST-GNN bundle is available for object_type")
    try:
        manifest = _read_json(bundle_dir / "model_manifest.json")
        normalization = _read_json(bundle_dir / "normalization.json")
        metrics = _read_json(bundle_dir / "metrics.json")
        model_horizons = [int(value) for value in manifest["prediction_horizons_s"]]
        target_horizons = [int(value) for value in requested_horizons if int(value) > 0]
        if not target_horizons:
            return _model_not_used("requested horizons do not match frozen model horizons")
        tensors = _build_st_gnn_tensors(track, model_horizons, normalization, effective_type)
        model = _load_torchscript_model(bundle_dir)
        with torch.inference_mode():
            _residual_mean, log_sigma, prediction = model(
                tensors["history_features"],
                tensors["edge_index"],
                tensors["edge_features"],
                tensors["physics_baseline"],
            )
        prediction = prediction.detach().cpu()
        log_sigma = log_sigma.detach().cpu()
        sigma_scale = float(
            metrics.get("st_gnn", {})
            .get("uncertainty_calibration", metrics.get("uncertainty_calibration", {}))
            .get("sigma_scale", 1.0)
        )
        predicted_path = []
        anchor_lat = float(track.get("lat", 0.0) or 0.0)
        anchor_lon = float(track.get("lon", 0.0) or 0.0)
        anchor_alt = float(track.get("alt", 0.0) or 0.0)
        for horizon in target_horizons:
            east_m, north_m, uncertainty = _interpolate_model_horizon(
                horizon,
                model_horizons,
                prediction[0],
                log_sigma[0],
                track,
                sigma_scale,
            )
            lat, lon = offset_to_lat_lon(
                anchor_lat,
                anchor_lon,
                east_m,
                north_m,
            )
            predicted_path.append(
                {
                    "horizon_s": horizon,
                    "lat": round(lat, 7),
                    "lon": round(lon, 7),
                    "alt": anchor_alt,
                    "uncertainty_radius_m": round(max(25.0, uncertainty), 3),
                    "prediction_confidence": round(_confidence_from_uncertainty(uncertainty), 4),
                    "offset_east_m": round(east_m, 3),
                    "offset_north_m": round(north_m, 3),
                }
            )
        return {
            "used": True,
            "reason": "",
            "predicted_path": predicted_path,
            "latency_ms": round((time.perf_counter() - start) * 1000.0, 3),
        }
    except Exception as exc:  # pragma: no cover - covered through fallback behavior
        return _model_not_used(f"TorchScript inference failed: {type(exc).__name__}: {exc}")


def _bundle_dir_for(object_type: str, summary: dict) -> Path | None:
    root = Path(__file__).resolve().parents[2]
    if object_type in {"aircraft", "uav", "unknown"} and summary["aircraft_model_available"]:
        return root / "models/track_threat/st_gnn_aircraft_kaggle_v1_candidate"
    if object_type == "ship" and summary["ship_model_available"]:
        return root / "models/track_threat/st_gnn_ship_kaggle_v1"
    return None


@lru_cache(maxsize=8)
def _load_torchscript_model_cached(model_path_str: str):
    return torch.jit.load(model_path_str, map_location="cpu").eval()


def _load_torchscript_model(bundle_dir: Path):
    return _load_torchscript_model_cached(str((bundle_dir / "model.ts").resolve()))


@lru_cache(maxsize=32)
def _read_json_cached(path_str: str) -> dict:
    return json.loads(Path(path_str).read_text(encoding="utf-8"))


def _read_json(path: Path) -> dict:
    return _read_json_cached(str(path.resolve()))


def _model_not_used(reason: str) -> dict:
    return {
        "used": False,
        "reason": reason,
        "predicted_path": [],
        "latency_ms": 0.0,
    }


def _build_st_gnn_tensors(track: dict, horizons: Sequence[int], normalization: dict, object_type: str) -> dict:
    history = _prepare_history(track, history_points=6)
    anchor = history[-1]
    node_rows = [_node_feature_row(point, anchor) for point in history]
    node_rows = _normalize_rows(node_rows, normalization["node_mean"], normalization["node_std"])
    physics_baseline = [_physics_offset(track, horizon) for horizon in horizons]
    history_features = torch.tensor([node_rows], dtype=torch.float32)
    physics_baseline_tensor = torch.tensor([physics_baseline], dtype=torch.float32)
    if object_type == "ship":
        edge_index = torch.tensor([[0], [0]], dtype=torch.long)
        edge_features = torch.tensor(
            _normalize_rows([[0.0, 0.0, 1.0, 0.0, 1.0, 0.0, 0.0, 1.0]], normalization["edge_mean"], normalization["edge_std"]),
            dtype=torch.float32,
        )
    else:
        edge_index = torch.zeros((2, 0), dtype=torch.long)
        edge_features = torch.zeros((0, 8), dtype=torch.float32)
    return {
        "history_features": history_features,
        "edge_index": edge_index,
        "edge_features": edge_features,
        "physics_baseline": physics_baseline_tensor,
    }


def _prepare_history(track: dict, history_points: int) -> List[dict]:
    history = list(track.get("history_path") or [])
    if not history:
        history = [track]
    history = sorted(history, key=lambda item: float(item.get("timestamp", 0.0) or 0.0))
    history = history[-history_points:]
    while len(history) < history_points:
        history.insert(0, dict(history[0]))
    return history


def _node_feature_row(point: dict, anchor: dict) -> List[float]:
    east, north = lat_lon_to_offset(
        float(anchor.get("lat", 0.0) or 0.0),
        float(anchor.get("lon", 0.0) or 0.0),
        float(point.get("lat", 0.0) or 0.0),
        float(point.get("lon", 0.0) or 0.0),
    )
    heading = math.radians(float(point.get("heading", anchor.get("heading", 0.0)) or 0.0))
    return [
        east,
        north,
        float(point.get("timestamp", 0.0) or 0.0) - float(anchor.get("timestamp", 0.0) or 0.0),
        float(point.get("speed", anchor.get("speed", 0.0)) or 0.0),
        math.sin(heading),
        math.cos(heading),
        float(point.get("alt", anchor.get("alt", 0.0)) or 0.0) - float(anchor.get("alt", 0.0) or 0.0),
        _clamp(float(point.get("confidence", anchor.get("confidence", 0.75)) or 0.75), 0.0, 1.0),
        1.0,
    ]


def _normalize_rows(rows: Sequence[Sequence[float]], mean: Sequence[float], std: Sequence[float]) -> List[List[float]]:
    normalized = []
    for row in rows:
        normalized.append(
            [
                (float(value) - float(mean[index])) / max(float(std[index]), 1e-6)
                for index, value in enumerate(row)
            ]
        )
    return normalized


def _physics_offset(track: dict, horizon_s: int) -> List[float]:
    speed = float(track.get("speed", 0.0) or 0.0)
    heading = math.radians(float(track.get("heading", 0.0) or 0.0))
    distance = speed * float(horizon_s)
    return [distance * math.sin(heading), distance * math.cos(heading)]


def _confidence_from_uncertainty(uncertainty_m: float) -> float:
    return _clamp(1.0 / (1.0 + uncertainty_m / 2_000.0), 0.1, 0.99)


def _model_version_for(object_type: str, summary: dict) -> str:
    if object_type in {"aircraft", "uav", "unknown"} and summary["aircraft_model_available"]:
        return "st_gnn_aircraft_kaggle_v1_candidate"
    if object_type == "ship" and summary["ship_model_available"]:
        return "st_gnn_ship_kaggle_v1"
    return "physics_baseline_v1"


def _model_status_for(object_type: str, summary: dict) -> str:
    if object_type in {"aircraft", "uav", "unknown"} and summary["aircraft_model_available"]:
        return "bundle_available_candidate_ade_gate_pending"
    if object_type == "ship" and summary["ship_model_available"]:
        return "bundle_available_gate_passed"
    return "physics_fallback"


def _predict_point(track: dict, horizon_s: int) -> dict:
    lat = float(track.get("lat", 0.0) or 0.0)
    lon = float(track.get("lon", 0.0) or 0.0)
    speed = float(track.get("speed", 0.0) or 0.0)
    heading = float(track.get("heading", 0.0) or 0.0)
    distance_m = speed * horizon_s
    next_lat, next_lon = destination_point(lat, lon, heading, distance_m)
    return {
        "horizon_s": int(horizon_s),
        "lat": round(next_lat, 7),
        "lon": round(next_lon, 7),
        "alt": float(track.get("alt", 0.0) or 0.0),
        "uncertainty_radius_m": round(max(50.0, distance_m * 0.08), 3),
        "prediction_confidence": round(_clamp(float(track.get("confidence", 0.75)) - horizon_s * 0.001, 0.1, 0.99), 4),
    }


def _track_from_detection(detection: dict) -> dict:
    track_id = str(detection.get("track_id") or f"trk-{detection.get('detection_id', 'unknown')}")
    point = _history_point(detection)
    return {
        "track_id": track_id,
        "object_type": _normalize_object_type(detection.get("object_type")),
        "lat": float(detection.get("lat", 0.0) or 0.0),
        "lon": float(detection.get("lon", 0.0) or 0.0),
        "alt": float(detection.get("alt", 0.0) or 0.0),
        "speed": float(detection.get("speed", 0.0) or 0.0),
        "heading": float(detection.get("heading", 0.0) or 0.0),
        "confidence": _clamp(float(detection.get("confidence", 0.75)), 0.0, 1.0),
        "track_quality": _clamp(float(detection.get("confidence", 0.75)), 0.0, 1.0),
        "last_update_time": float(detection.get("timestamp", 0.0) or 0.0),
        "history_path": [point],
        "metadata": {"source": "track_state_updater"},
    }


def _update_track(track: dict, detection: dict) -> dict:
    track.update(
        {
            "lat": float(detection.get("lat", track.get("lat", 0.0)) or 0.0),
            "lon": float(detection.get("lon", track.get("lon", 0.0)) or 0.0),
            "alt": float(detection.get("alt", track.get("alt", 0.0)) or 0.0),
            "speed": float(detection.get("speed", track.get("speed", 0.0)) or 0.0),
            "heading": float(detection.get("heading", track.get("heading", 0.0)) or 0.0),
            "confidence": _clamp(float(detection.get("confidence", track.get("confidence", 0.75))), 0.0, 1.0),
            "last_update_time": float(detection.get("timestamp", track.get("last_update_time", 0.0)) or 0.0),
        }
    )
    history = list(track.get("history_path") or [])
    history.append(_history_point(detection))
    track["history_path"] = history[-50:]
    track["track_quality"] = round((float(track.get("track_quality", 0.75)) + float(track["confidence"])) / 2.0, 4)
    return track


def _match_track(detection: dict, tracks: Sequence[dict]) -> dict | None:
    detection_id = str(detection.get("detection_id") or "")
    for track in tracks:
        if detection_id and str(track.get("track_id", "")).endswith(detection_id):
            return track
    if not tracks:
        return None
    best = min(
        tracks,
        key=lambda item: haversine_m(
            float(detection.get("lat", 0.0)),
            float(detection.get("lon", 0.0)),
            float(item.get("lat", 0.0)),
            float(item.get("lon", 0.0)),
        ),
    )
    distance = haversine_m(float(detection.get("lat", 0.0)), float(detection.get("lon", 0.0)), float(best.get("lat", 0.0)), float(best.get("lon", 0.0)))
    return best if distance <= 5_000.0 else None


def _history_point(item: dict) -> dict:
    return {
        "timestamp": float(item.get("timestamp", 0.0) or 0.0),
        "lat": float(item.get("lat", 0.0) or 0.0),
        "lon": float(item.get("lon", 0.0) or 0.0),
        "alt": float(item.get("alt", 0.0) or 0.0),
        "speed": float(item.get("speed", 0.0) or 0.0),
        "heading": float(item.get("heading", 0.0) or 0.0),
        "confidence": _clamp(float(item.get("confidence", 0.75)), 0.0, 1.0),
    }


def _connected_groups(tracks: Sequence[dict], relations: Sequence[dict]) -> List[dict]:
    ids = [str(track.get("track_id") or track.get("detection_id")) for track in tracks]
    adjacency = {track_id: set() for track_id in ids}
    for relation in relations:
        left = relation["source_track_id"]
        right = relation["target_track_id"]
        adjacency.setdefault(left, set()).add(right)
        adjacency.setdefault(right, set()).add(left)
    seen = set()
    groups = []
    for track_id in ids:
        if track_id in seen:
            continue
        stack = [track_id]
        component = []
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            component.append(current)
            stack.extend(sorted(adjacency.get(current, set()) - seen))
        if len(component) >= 2:
            member_tracks = [track for track in tracks if str(track.get("track_id") or track.get("detection_id")) in component]
            groups.append(_build_group(len(groups) + 1, member_tracks, component))
    return groups


def _build_group(index: int, tracks: Sequence[dict], member_ids: Sequence[str]) -> dict:
    lats = [float(track.get("lat", 0.0)) for track in tracks]
    lons = [float(track.get("lon", 0.0)) for track in tracks]
    types = {_normalize_object_type(track.get("object_type")) for track in tracks}
    group_type = "air_formation" if types == {"aircraft"} else "surface_group" if types == {"ship"} else "mixed_group"
    return {
        "group_id": f"group-{index:03d}",
        "group_type": group_type,
        "member_track_ids": sorted(member_ids),
        "centroid": {"lat": round(sum(lats) / len(lats), 7), "lon": round(sum(lons) / len(lons), 7)},
        "cohesion_score": 0.82,
        "evidence": ["成员目标距离、航向和速度相近，构成同一关系连通分量。"],
    }


def _type_scores(object_type: str, confidence: float, speed: float, alt: float) -> Dict[str, float]:
    scores = {value: 0.05 for value in OBJECT_TYPES}
    scores[object_type] = max(confidence, 0.5)
    if alt > 1000 and speed > 80:
        scores["aircraft"] = max(scores["aircraft"], 0.82)
    if alt < 100 and 1 <= speed <= 25:
        scores["ship"] = max(scores["ship"], 0.78)
    if alt > 50 and speed < 90:
        scores["uav"] = max(scores["uav"], 0.62)
    total = sum(scores.values())
    return {key: round(value / total, 4) for key, value in scores.items()}


_OBJECT_TYPE_ALIASES: Dict[str, str] = {
    "aircraft": "aircraft",
    "air": "aircraft",
    "fighter": "aircraft",
    "bomber": "aircraft",
    "helicopter": "aircraft",
    "awacs": "aircraft",
    "fixed_wing": "aircraft",
    "rotary_wing": "aircraft",
    "missile": "aircraft",
    "ship": "ship",
    "vessel": "ship",
    "surface": "ship",
    "surface_vessel": "ship",
    "warship": "ship",
    "destroyer": "ship",
    "frigate": "ship",
    "carrier": "ship",
    "corvette": "ship",
    "patrol_boat": "ship",
    "submarine": "ship",
    "merchant": "ship",
    "fishing": "ship",
    "uav": "uav",
    "drone": "uav",
    "unmanned": "uav",
    "unknown": "unknown",
}


def _normalize_object_type(value: Any) -> str:
    normalized = str(value or "unknown").strip().lower().replace("-", "_").replace(" ", "_")
    return _OBJECT_TYPE_ALIASES.get(normalized, "unknown")


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def heading_difference(left: float, right: float) -> float:
    return abs((left - right + 180.0) % 360.0 - 180.0)


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    return 2.0 * EARTH_RADIUS_M * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def lat_lon_to_offset(anchor_lat: float, anchor_lon: float, lat: float, lon: float) -> tuple[float, float]:
    north = math.radians(lat - anchor_lat) * EARTH_RADIUS_M
    east = math.radians(lon - anchor_lon) * EARTH_RADIUS_M * math.cos(math.radians(anchor_lat))
    return east, north


def offset_to_lat_lon(anchor_lat: float, anchor_lon: float, east_m: float, north_m: float) -> tuple[float, float]:
    lat = anchor_lat + math.degrees(north_m / EARTH_RADIUS_M)
    lon = anchor_lon + math.degrees(east_m / (EARTH_RADIUS_M * max(math.cos(math.radians(anchor_lat)), 1e-6)))
    return lat, lon


def destination_point(lat: float, lon: float, heading_deg: float, distance_m: float) -> tuple[float, float]:
    bearing = math.radians(heading_deg)
    phi1 = math.radians(lat)
    lambda1 = math.radians(lon)
    angular = distance_m / EARTH_RADIUS_M
    phi2 = math.asin(math.sin(phi1) * math.cos(angular) + math.cos(phi1) * math.sin(angular) * math.cos(bearing))
    lambda2 = lambda1 + math.atan2(
        math.sin(bearing) * math.sin(angular) * math.cos(phi1),
        math.cos(angular) - math.sin(phi1) * math.sin(phi2),
    )
    return math.degrees(phi2), math.degrees(lambda2)
