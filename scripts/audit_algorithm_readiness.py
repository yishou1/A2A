"""Read-only algorithm inventory: readiness is not proof of real inference or accuracy.

Run inside a2a-core. Never registers, activates, restarts or predicts with a service.
Only allowlisted execution-mode environment variables are collected from processes.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from urllib.request import urlopen

import yaml


MODE_KEYS = {'TIA_USE_MOCK', 'RTDETR_USE_MOCK', 'RTDETR_COMPUTE_PROFILE',
             'TIA_COMPUTE_PROFILE', 'A2A_CONTAINER_MODE'}

BASELINE_FIELDS = {
    'params': ('model_profile.parameter_count',),
    'flops': ('model_profile.flops',),
    'bandwidth_requirement': ('resource_requirements.min_bandwidth_mbps',),
    'compute_resource': ('resource_requirements.min_cpu_cores', 'resource_requirements.min_gpu_count',
                         'resource_requirements.min_memory_mb'),
}


def get_json(url):
    try:
        with urlopen(url, timeout=3) as response:
            return {'http_status': response.status, 'body': json.load(response)}
    except Exception as exc:
        return {'error': str(exc)}


def process_modes(root, algorithm):
    pid_path = root / '.runtime/pids' / f'algorithm-{algorithm}.pid'
    if not pid_path.is_file():
        return {}
    try:
        pid = int(pid_path.read_text().strip())
        command = Path(f'/proc/{pid}/cmdline').read_bytes().replace(b'\0', b' ').decode()
        if f'services/{algorithm}/app/main.py' not in command:
            return {'error': 'PID no longer belongs to the expected algorithm'}
        entries = Path(f'/proc/{pid}/environ').read_bytes().split(b'\0')
        values = {}
        for entry in entries:
            key, _, value = entry.partition(b'=')
            if key.decode(errors='replace') in MODE_KEYS:
                values[key.decode()] = value.decode(errors='replace')
        return values
    except (OSError, ValueError) as exc:
        return {'error': str(exc)}


def resource_profile_gaps(card):
    model = card.get('model_profile')
    resources = card.get('resource_requirements')
    model = model if isinstance(model, dict) else {}
    resources = resources if isinstance(resources, dict) else {}
    gaps = []
    for field in ('parameter_count', 'flops'):
        value = model.get(field)
        explanation = model.get(f'{field}_text')
        has_explanation = isinstance(explanation, str) and bool(explanation.strip())
        if value is None and has_explanation:
            continue
        if type(value) is not int or value < 0 or (value == 0 and not has_explanation):
            gaps.append(f'model_profile.{field}')
    for field, minimum in (('min_cpu_cores', 1), ('min_gpu_count', 0), ('min_memory_mb', 1)):
        value = resources.get(field)
        if type(value) is not int or value < minimum:
            gaps.append(f'resource_requirements.{field}')
    bandwidth = resources.get('min_bandwidth_mbps', resources.get('bandwidth_mbps'))
    if type(bandwidth) not in (int, float) or not math.isfinite(bandwidth) or bandwidth <= 0:
        gaps.append('resource_requirements.min_bandwidth_mbps')
    return gaps


def training_script_check(root, package_root, metadata):
    if 'training_script' not in metadata and 'training_script_sha256' not in metadata:
        return None
    script = metadata.get('training_script')
    expected = metadata.get('training_script_sha256')
    target = (package_root / script).resolve() if isinstance(script, str) and script else None
    present = target is not None and target.is_relative_to(package_root) and target.is_file()
    expected = expected.lower() if isinstance(expected, str) else None
    actual = None
    lf_variant_matches = False
    if present:
        content = target.read_bytes()
        actual = hashlib.sha256(content).hexdigest()
        if expected and actual != expected and b'\r\n' in content:
            lf_variant_matches = hashlib.sha256(content.replace(b'\r\n', b'\n')).hexdigest() == expected
    return {
        'path': str(target.relative_to(root)) if target is not None and target.is_relative_to(root) else script,
        'present': present,
        'sha256_matches': present and expected is not None and actual == expected,
        'actual_sha256': actual,
        'expected_sha256': expected,
        'lf_variant_matches': lf_variant_matches,
    }


def function_mapping_coverage(catalog, cards):
    by_id = {entry['function_id']: entry for entry in catalog}
    covered, handoffs, invalid = set(), set(), []
    for path, card in cards:
        for mapping in card.get('operational_functions') or []:
            function_id = mapping.get('function_id')
            canonical = by_id.get(function_id)
            matches = canonical and all(
                mapping.get(field) == canonical[field] for field in ('function_code', 'function_name')
            )
            role = mapping.get('role', 'primary')
            level = mapping.get('coverage_level', 'full')
            if (not matches or role not in {'primary', 'supporting', 'orchestrator', 'handoff'}
                    or level not in {'full', 'partial', 'advisory', 'external_handoff'}):
                invalid.append({'path': path, 'function_id': function_id})
                continue
            covered.add(function_id)
            if role == 'handoff' and level == 'external_handoff':
                handoffs.add(function_id)
    return {
        'catalog_count': len(by_id), 'covered_count': len(covered),
        'missing_ids': sorted(by_id.keys() - covered),
        'external_handoff_ids': sorted(handoffs),
        'invalid_declarations': invalid,
    }


def audit_catalog(root):
    cards, training_scripts, mapping_coverage = [], {}, {}
    for package in ('algorithmrepo', 'commander'):
        package_root = root / package
        declarations = []
        for path in sorted((package_root / 'examples').glob('*/*/algorithm_card.yaml')):
            card = yaml.safe_load(path.read_text(encoding='utf-8'))
            relative_path = path.relative_to(root).as_posix()
            declarations.append((relative_path, card))
            cards.append({
                'path': relative_path, 'algorithm_id': card['algorithm_id'],
                'version': str(card['version']), 'backend_type': card.get('backend_type'),
                'card_status': card.get('status'),
                'resource_profile_gaps': resource_profile_gaps(card),
            })
        for directory in ('models', 'examples'):
            for path in sorted((package_root / directory).rglob('*.metadata.json')):
                metadata = json.loads(path.read_text(encoding='utf-8'))
                check = training_script_check(root, package_root, metadata)
                if check is not None:
                    training_scripts[str(path.relative_to(root))] = check
        catalog_path = package_root / 'config/operational_function_catalog.yaml'
        catalog = yaml.safe_load(catalog_path.read_text(encoding='utf-8'))['functions']
        mapping_coverage[package] = {
            'catalog_path': catalog_path.relative_to(root).as_posix(),
            'version_1_0_0': function_mapping_coverage(
                catalog, [(path, card) for path, card in declarations if str(card['version']) == '1.0.0'],
            ),
            'all_versions': function_mapping_coverage(catalog, declarations),
        }
    return {
        'catalog_cards': cards, 'training_scripts': training_scripts,
        'function_mapping_coverage': mapping_coverage,
        'shared_contract_audit': shared_contract_audit(root),
    }


def normalized_sha256(path):
    return hashlib.sha256(path.read_bytes().replace(b'\r\n', b'\n')).hexdigest()


def shared_contract_audit(root):
    """Report source drift between the two generic service trees without changing either tree."""
    relative_paths = (
        'services/a2a_algorithms_common/clustering.py',
        'services/a2a_algorithms_common/federated_fedavg.py',
        'services/a2a_algorithms_common/http_service.py',
        'services/a2a_algorithms_common/service_predictors.py',
    )
    rows = []
    for relative in relative_paths:
        paths = {package: root / package / relative for package in ('algorithmrepo', 'commander')}
        hashes = {
            package: normalized_sha256(path) if path.is_file() else None
            for package, path in paths.items()
        }
        rows.append({
            'path': relative,
            'algorithmrepo_present': hashes['algorithmrepo'] is not None,
            'commander_present': hashes['commander'] is not None,
            'algorithmrepo_sha256_lf': hashes['algorithmrepo'],
            'commander_sha256_lf': hashes['commander'],
            'status': 'MATCH' if hashes['algorithmrepo'] == hashes['commander'] and hashes['algorithmrepo'] else 'DRIFT',
        })
    return {
        'scope': 'read_only_shared_generic_service_sources',
        'entries': rows,
        'drift_count': sum(row['status'] == 'DRIFT' for row in rows),
    }


def audit_active_profiles(snapshot, local_cards):
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get('algorithms'), list):
        raise ValueError('An active registry snapshot must contain an algorithms list')
    identity_fields = ('algorithm_id', 'version', 'backend_type')
    by_identity = {}
    for card in local_cards:
        identity = tuple(card[field] for field in identity_fields)
        by_identity.setdefault(identity, []).append(card['path'])

    rows, seen = [], set()
    for entry in snapshot['algorithms']:
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(field), str) and entry[field].strip() for field in identity_fields
        ):
            raise ValueError('Active registry entries require algorithm_id, version and backend_type')
        identity = tuple(entry[field] for field in identity_fields)
        if identity in seen:
            raise ValueError(f'Duplicate active registry tuple: {identity}')
        seen.add(identity)
        rows.append({
            **dict(zip(identity_fields, identity)),
            'source_cards': sorted(by_identity.get(identity, [])),
            'resource_profile_gaps': resource_profile_gaps(entry),
        })
    rows.sort(key=lambda row: tuple(row[field] for field in identity_fields))
    return {
        'active_count': len(rows),
        'entries_with_gaps': sum(bool(row['resource_profile_gaps']) for row in rows),
        'entries_without_local_card': sum(not row['source_cards'] for row in rows),
        'entries': rows,
    }


def audit_resource_baseline(baseline, local_cards, active_profiles=None):
    """Compare historical IDs without guessing the original version or backend."""
    if not isinstance(baseline, dict) or not isinstance(baseline.get('assets'), dict) or not baseline['assets']:
        raise ValueError('A resource baseline must contain an assets mapping')
    local_by_id, active_by_id = {}, {}
    for card in local_cards:
        local_by_id.setdefault(card['algorithm_id'], []).append(card)
    if active_profiles is not None:
        for entry in active_profiles['entries']:
            active_by_id.setdefault(entry['algorithm_id'], []).append(entry)

    def compare(records, fields):
        candidates = []
        for record in records:
            gaps = set(record['resource_profile_gaps'])
            candidates.append({
                **record,
                'baseline_field_gaps': {
                    field: [key for key in BASELINE_FIELDS[field] if key in gaps]
                    for field in fields
                },
            })
        return candidates

    assets = []
    for algorithm_id, fields in baseline['assets'].items():
        if (not isinstance(fields, list) or not fields
                or any(not isinstance(field, str) or field not in BASELINE_FIELDS for field in fields)
                or len(fields) != len(set(fields))):
            raise ValueError(f'Invalid resource baseline fields for {algorithm_id}: {fields}')
        assets.append({
            'algorithm_id': algorithm_id,
            'historical_missing_fields': fields,
            'local_candidates': compare(local_by_id.get(algorithm_id, []), fields),
            'active_candidates': (compare(active_by_id.get(algorithm_id, []), fields)
                                  if active_profiles is not None else None),
        })
    return {
        'source': baseline.get('source'),
        'revision': baseline.get('revision'),
        'historical_identity': 'algorithm_id_only',
        'historical_asset_count': len(assets),
        'historical_gap_count': sum(len(row['historical_missing_fields']) for row in assets),
        'asset_ids_without_local_card': [row['algorithm_id'] for row in assets if not row['local_candidates']],
        'asset_ids_without_active_entry': (
            [row['algorithm_id'] for row in assets if not row['active_candidates']]
            if active_profiles is not None else None
        ),
        'local_cards_with_all_baseline_fields': sum(
            not any(card['baseline_field_gaps'].values())
            for row in assets for card in row['local_candidates']
        ),
        'assets': assets,
    }


def inspect_package(root, card_path, active):
    card = yaml.safe_load(card_path.read_text())
    algorithm = card['algorithm_id']
    runtime = card['machine_spec']['runtime']
    result = {'algorithm_id': algorithm, 'version': str(card['version']),
              'backend': card['backend_type'], 'card_status': card.get('status'),
              'registered_active': algorithm in active,
              'resource_profile_gaps': resource_profile_gaps(card),
              'correctness': 'NOT_EVALUATED: no labeled representative evaluation was performed'}
    result['declared_usage_limits'] = (card.get('agent_card') or {}).get('when_not_to_use', [])
    result['contract_fixture'] = algorithm == 'onnx_text_classifier'
    if card['backend_type'] == 'onnx':
        path = card_path.parent / runtime.get('model_uri', '')
        result.update(model_file_present=path.is_file(), model_bytes=path.stat().st_size if path.is_file() else 0,
                      assessment='NATIVE_MODEL_PRESENT_NOT_EXECUTED' if path.is_file() else 'MODEL_MISSING')
        return result
    result['health'] = get_json(runtime['health_endpoint'])
    result['metadata'] = get_json(runtime['metadata_endpoint'])
    result['process_modes'] = modes = process_modes(root, algorithm)
    service_path = root / 'commander/services' / algorithm / 'app/main.py'
    source = service_path.read_text() if service_path.is_file() else ''
    result['tia_service'] = tia = 'tia_predictors' in source
    mode = (result['metadata'].get('body') or {}).get('inference_mode')
    if tia and mode is None and 'TIA_USE_MOCK' in modes:
        mode = 'real_requested' if modes['TIA_USE_MOCK'] in ('0', 'false', 'False') else 'mock'
    result['execution_mode'] = mode or 'unspecified'
    health = result['health'].get('body') or {}
    if 'error' in result['health']:
        result['assessment'] = 'HTTP_UNAVAILABLE'
    elif mode == 'mock':
        result['assessment'] = 'MOCK_NOT_REAL'
    elif not health.get('ok') or health.get('model_loaded') is False:
        result['assessment'] = 'NOT_READY'
    elif mode == 'real':
        result['assessment'] = 'REAL_REPORTED_NOT_ACCURACY_VALIDATED'
    else:
        result['assessment'] = 'HTTP_READY_REALITY_UNVERIFIED'
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--output', type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--catalog-only', action='store_true', help='Check local catalog fields and script hashes without contacting services.')
    mode.add_argument('--require-real', action='store_true', help='Fail unless every package has a checked real/deterministic path and a real native ONNX backend.')
    parser.add_argument('--active-registry-snapshot', type=Path, help='Compare an exported active registry inventory against local cards in catalog-only mode.')
    parser.add_argument('--resource-baseline', type=Path, help='Compare a historical asset list and field gaps in catalog-only mode.')
    args = parser.parse_args()
    if args.active_registry_snapshot and not args.catalog_only:
        parser.error('--active-registry-snapshot requires --catalog-only')
    if args.resource_baseline and not args.catalog_only:
        parser.error('--resource-baseline requires --catalog-only')
    root = args.root.resolve()
    if args.catalog_only:
        report = audit_catalog(root)
        if args.active_registry_snapshot:
            snapshot = json.loads(args.active_registry_snapshot.read_text(encoding='utf-8-sig'))
            report['active_resource_profiles'] = audit_active_profiles(snapshot, report['catalog_cards'])
        if args.resource_baseline:
            baseline = json.loads(args.resource_baseline.read_text(encoding='utf-8-sig'))
            report['resource_baseline'] = audit_resource_baseline(
                baseline, report['catalog_cards'], report.get('active_resource_profiles'),
            )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        return
    registry = get_json('http://127.0.0.1:8088/algorithms?active_only=true')
    if 'error' in registry or not isinstance((registry.get('body') or {}).get('algorithms'), list):
        raise SystemExit(f'Cannot establish active algorithm inventory: {registry}')
    active = {item['algorithm_id'] for item in registry['body']['algorithms']}
    # Runtime registration uses the canonical algorithm repository cards.
    cards = sorted((root / 'algorithmrepo/examples').glob('*/[0-9]*.[0-9]*.[0-9]*/algorithm_card.yaml'))
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(lambda card: inspect_package(root, card, active), cards))
    provenance = {}
    integrity = {}
    for base in (root / 'algorithmrepo/models', root / 'commander/models'):
        for path in sorted(base.rglob('*.metadata.json')):
            try:
                key = str(path.relative_to(root))
                metadata = json.loads(path.read_text())
                provenance[key] = metadata
                checks = {}
                training = training_script_check(root, base.parent, metadata)
                if training is not None:
                    checks['training_script'] = training
                for field, hash_field in (('artifact_path', 'artifact_sha256'),
                                          ('generator_source', 'generator_source_sha256')):
                    if metadata.get(field) and metadata.get(hash_field):
                        target = base.parent / metadata[field]
                        actual = None
                        if target.is_file():
                            content = target.read_bytes()
                            if field == 'generator_source':
                                content = content.decode('utf-8').replace('\r\n', '\n').encode('utf-8')
                            actual = hashlib.sha256(content).hexdigest()
                        checks[field] = {'path': str(target.relative_to(root)),
                                         'present': target.is_file(), 'sha256_matches': actual == metadata[hash_field]}
                dataset = metadata.get('dataset') or {}
                if dataset.get('path') and dataset.get('sha256'):
                    target = base.parent / dataset['path']
                    actual = hashlib.sha256(target.read_bytes()).hexdigest() if target.is_file() else None
                    checks['dataset'] = {'path': str(target.relative_to(root)),
                                         'present': target.is_file(), 'sha256_matches': actual == dataset['sha256']}
                    if target.is_file():
                        try:
                            canonical = target.read_text(encoding='utf-8').replace('\r\n', '\n').encode('utf-8')
                            checks['dataset']['lf_normalized_sha256_matches'] = hashlib.sha256(canonical).hexdigest() == dataset['sha256']
                        except UnicodeError:
                            pass
                if checks:
                    integrity[key] = checks
            except (OSError, ValueError) as exc:
                provenance[str(path.relative_to(root))] = {'error': str(exc)}
    counts = {}
    for row in rows:
        counts[row['assessment']] = counts.get(row['assessment'], 0) + 1
    cache = root / 'commander/build/CMakeCache.txt'
    onnx_build = next((line for line in cache.read_text().splitlines()
                       if line.startswith('ALGOLIB_WITH_ONNXRUNTIME:')), 'unknown') if cache.is_file() else 'unknown'
    report = {'timestamp_utc': datetime.now(timezone.utc).isoformat(),
              'scope': 'Read-only package, registration, HTTP readiness, process mode and artifact provenance audit; no activation or operational execution.',
              'counts': counts, 'active_registered': len(active), 'packages': rows,
              'artifact_provenance': provenance, 'artifact_integrity': integrity,
              'asset_presence': {relative: (root / relative).is_file() for relative in (
                  'commander/models/checkpoints/graph_relation_gnn_s.safetensors',
                  'algorithmrepo/models/checkpoints/graph_relation_gnn_s.safetensors',
                  'commander/models/conditional_tabular_gan_generator.pt',
                  'algorithmrepo/models/conditional_tabular_gan_generator.pt',
                  'commander/models/checkpoints/motr_tracker.pt',
                  'commander/models/checkpoints/motr_tracker_battlefield.pt',
                  'algorithmrepo/models/checkpoints/motr_tracker.pt',
                  'algorithmrepo/models/checkpoints/motr_tracker_battlefield.pt',
                  'algorithmrepo/models/checkpoints/marl_policy.pt',
                  'algorithmrepo/models/checkpoints/odconv_refiner.pt',
              )},
              'algolib_onnx_build': onnx_build, 'registry_error': registry.get('error')}
    blockers = []
    for row in rows:
        if row.get('contract_fixture'):
            blockers.append(f"{row['algorithm_id']}: constant-logit integration fixture, not a trained semantic classifier")
        if not row['registered_active']:
            blockers.append(f"{row['algorithm_id']}: not active")
        if row['backend'] == 'onnx':
            if onnx_build != 'ALGOLIB_WITH_ONNXRUNTIME:BOOL=ON' or not row.get('model_file_present'):
                blockers.append(f"{row['algorithm_id']}: real native ONNX backend/model unavailable")
        elif (row.get('execution_mode') not in {'real', 'deterministic'}
              or not (row['health'].get('body') or {}).get('ready_for_real')):
            blockers.append(f"{row['algorithm_id']}: {row['assessment']}, real readiness not established")
    report['real_readiness_gate'] = {'passed': not blockers, 'blockers': blockers,
                                      'accuracy_validated': False}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'packages': len(rows), 'active_registered': len(active), 'counts': counts}, ensure_ascii=False))
    for row in rows:
        print(f"{row['algorithm_id']}: {row['assessment']}; active={row['registered_active']}; mode={row.get('execution_mode', 'native')}")
    if args.require_real and blockers:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
