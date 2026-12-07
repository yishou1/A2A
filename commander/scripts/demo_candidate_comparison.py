"""Run the scheduler against three loopback workers using a sample data job."""

import argparse
from collections import Counter
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import multiprocessing
from pathlib import Path
import sys
from threading import BoundedSemaphore
from urllib.request import Request, build_opener, ProxyHandler

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from commander_agent.scheduling_policy import SchedulingPolicy


def serve_worker(name, limit, reserved, ready):
    capacity = BoundedSemaphore(limit)
    for _ in range(reserved):
        capacity.acquire()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def reply(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path != '/health':
                return self.reply(404, {'status': 'not_found'})
            self.reply(200, {'name': name, 'role': 'sample_data_processing', 'metadata': {
                'max_concurrent_tasks': limit, 'available_task_slots': limit - reserved,
                'active_tasks': reserved,
            }})

        def do_POST(self):
            if self.path != '/run':
                return self.reply(404, {'status': 'not_found'})
            if not capacity.acquire(blocking=False):
                return self.reply(503, {'status': 'busy'})
            try:
                length = int(self.headers.get('Content-Length', 0))
                if not 0 < length <= 1024:
                    return self.reply(400, {'status': 'invalid_input'})
                try:
                    items = json.loads(self.rfile.read(length)).get('items')
                except (ValueError, AttributeError):
                    return self.reply(400, {'status': 'invalid_input'})
                if not isinstance(items, list) or not items or not all(isinstance(item, str) for item in items):
                    return self.reply(400, {'status': 'invalid_input'})
                self.reply(200, {'status': 'completed', 'worker': name, 'counts': dict(Counter(items))})
            finally:
                capacity.release()

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        ready.send(server.server_port)
        ready.close()
        server.serve_forever()


def run_comparison():
    ctx = multiprocessing.get_context('spawn')
    http = build_opener(ProxyHandler({}))
    processes = []
    workers = []

    def query(instance, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(f'http://{instance}{path}', data=data, headers={'Content-Type': 'application/json'})
        with http.open(request, timeout=3) as response:
            return json.load(response)

    try:
        profiles = [('数据处理 Agent-A', 2, 1), ('数据处理 Agent-B', 4, 0), ('数据处理 Agent-C', 3, 1)]
        for name, capacity, reserved in profiles:
            receiver, sender = ctx.Pipe(duplex=False)
            process = ctx.Process(target=serve_worker, args=(name, capacity, reserved, sender))
            process.start()
            processes.append(process)
            sender.close()
            with receiver:
                if not receiver.poll(8):
                    raise RuntimeError(f'{name} did not open a port')
                instance = f'127.0.0.1:{receiver.recv()}'
            workers.append({**query(instance, '/health'), 'instance_key': instance})

        ranked = SchedulingPolicy().rank(workers, instance_key=lambda row: row['instance_key'])
        winner = ranked[0]
        selected = winner['instance_key']
        result = query(selected, '/run', {'items': ['online', 'offline', 'online']})
        if result != {'status': 'completed', 'worker': winner['name'], 'counts': {'online': 2, 'offline': 1}}:
            raise RuntimeError('Selected worker returned an unexpected result')
        names = {row['instance_key']: row['name'] for row in workers}
        candidates = []
        for row in winner['_scheduling_candidates']:
            candidate = {**row, 'name': names[row['instance_key']], 'selected': row['instance_key'] == selected}
            if candidate['selected']:
                candidate['execution_status'] = result['status']
            candidates.append(candidate)
        return {'kind': 'isolated_candidate_comparison', 'selected_at': datetime.now(timezone.utc).isoformat(),
                'policy': winner['_selection_policy'], 'candidates': candidates,
                'selected_instance': selected, 'result': result}
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
            process.join(timeout=5)
            if process.is_alive():
                process.kill()
                process.join()
            process.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, help='Write comparison and actual sample result as JSON')
    args = parser.parse_args()
    report = json.dumps(run_comparison(), ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(report, encoding='utf-8')
    else:
        print(report, end='')
