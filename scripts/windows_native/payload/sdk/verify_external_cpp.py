"""Verify the standalone EXE from a temporary folder outside the installation."""
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / 'sdk'
REPORT = ROOT / 'data/external-cpp-test.json'


def main():
    report = {'at_utc': datetime.now(timezone.utc).isoformat(), 'checks': []}
    trace_id = 'external-cpp-' + uuid.uuid4().hex
    onnx = json.loads((SDK / 'request_onnx.json').read_text(encoding='utf-8'))
    python = json.loads((SDK / 'request_python.json').read_text(encoding='utf-8'))
    missing = {**onnx, 'algorithm_id': '__external_cpp_missing_algorithm__'}
    invalid = {**onnx, 'inputs': {'features': [[0.2, 0.3]]}}
    with tempfile.TemporaryDirectory(prefix='A2A-External-CPP-') as temporary:
        isolated = Path(temporary)
        assert not isolated.is_relative_to(ROOT)
        exe = isolated / 'external_cpp_client.exe'
        shutil.copy2(SDK / exe.name, exe)
        report.update(client_working_directory=str(isolated), caller_project_dlls=[], trace_id=trace_id)
        for name, payload, valid in [('onnx', onnx, True), ('python', python, True),
                                     ('unknown_algorithm', missing, False), ('invalid_input', invalid, False)]:
            payload = {**payload, 'request_id': trace_id + '-' + name, 'trace_id': trace_id}
            request_file = isolated / (name + '.request.json')
            response_file = isolated / (name + '.response.json')
            request_file.write_text(json.dumps(payload), encoding='utf-8')
            process = subprocess.run([str(exe), '127.0.0.1', '8088', str(request_file), str(response_file)],
                                     cwd=isolated, capture_output=True, text=True, encoding='utf-8', timeout=90)
            response = json.loads(response_file.read_text(encoding='utf-8'))
            status = int(process.stdout.splitlines()[0].split()[1])
            ok = (process.returncode == 0 and status == 200 and response.get('ok') is True) if valid else (
                process.returncode == 2 and status >= 400 and response.get('ok') is False)
            if name == 'onnx':
                outputs = response.get('outputs', {})
                usage = response.get('usage', {})
                probabilities = outputs.get('class_probabilities', [])
                ok = ok and usage.get('session_backend') == 'onnxruntime' and usage.get('execution_provider') == 'cpu'
                ok = ok and len(outputs.get('predicted_class_indices', [])) == 2 and len(probabilities) == 2
                ok = ok and all(len(row) == 3 and abs(sum(row)-1) < 1e-4 for row in probabilities)
            if name == 'python':
                outputs = response.get('outputs', {})
                rows = outputs.get('predictions', [])
                runtime = outputs.get('model_runtime', {})
                ok = ok and runtime.get('used') is True and bool(runtime.get('artifact_sha256'))
                ok = ok and outputs.get('observation_count') == 2 and len(rows) == 2
                ok = ok and {r.get('observation_id') for r in rows} == {'cpp-observation-001', 'cpp-observation-002'}
                ok = ok and all(abs(sum(r['posterior_probabilities'].values())-1) < 1e-4 for r in rows)
            report['checks'].append({'name': name, 'ok': bool(ok), 'http_status': status,
                                     'client_exit_code': process.returncode, 'response': response})
            print(name, 'PASS' if ok else 'FAIL', 'HTTP', status, 'exit', process.returncode, flush=True)
        # An invalid hostname deterministically exercises WinHTTP transport errors.
        process = subprocess.run([str(exe), 'invalid host name', '8088'], cwd=isolated,
                                 capture_output=True, text=True, encoding='utf-8', timeout=30)
        ok = process.returncode == 1 and 'ERROR:' in process.stderr
        report['checks'].append({'name': 'transport_error', 'ok': ok, 'client_exit_code': process.returncode,
                                 'stderr': process.stderr.strip()})
        print('transport_error', 'PASS' if ok else 'FAIL', 'exit', process.returncode, flush=True)
    report['ok'] = all(row['ok'] for row in report['checks'])
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print('Report:', REPORT, flush=True)
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
