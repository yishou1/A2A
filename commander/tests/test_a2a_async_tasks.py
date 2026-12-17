from __future__ import annotations

import asyncio
import os
import tempfile
import unittest
from pathlib import Path

from a2a_protocol.server import A2ABaseAgent
from protocol_contracts import validate_task_payload


class FastAsyncAgent(A2ABaseAgent):
    def execute_task(self, payload):
        return {"result": {"accepted_for_processing": True}}, "done"


class AsyncTaskInterfaceTest(unittest.IsolatedAsyncioTestCase):
    async def test_async_skill_returns_receipt_and_persists_final_result(self):
        old_skills = os.environ.get("A2A_ASYNC_SKILLS")
        os.environ["A2A_ASYNC_SKILLS"] = "decision_planning_analysis"
        try:
            with tempfile.TemporaryDirectory() as temp:
                agent = FastAsyncAgent(
                    name="AsyncTestAgent",
                    description="test",
                    role="decision_planning",
                    port=19001,
                    skills=[
                        {
                            "id": "decision_planning_analysis",
                            "name": "test",
                            "output_schema": {"type": "object"},
                        }
                    ],
                    idempotency_db_path=str(Path(temp) / "idempotency.db"),
                )
                payload = validate_task_payload(
                    {
                        "schema_version": "1.0",
                        "workflow_id": "wf-1",
                        "work_item": "wi-1",
                        "command": "decision_planning_analysis",
                        "required_skill": "decision_planning_analysis",
                        "input": {"value": 1},
                        "output_hint": "result",
                    },
                    agent.skill_definition("decision_planning_analysis"),
                )

                receipt = await agent._submit_async_task(
                    payload,
                    "decision_planning_analysis",
                    "wi-1",
                )
                self.assertEqual(receipt.status_code, 202)
                receipt_body = bytes(receipt.body).decode("utf-8")
                self.assertIn('"status":"submitted"', receipt_body)
                self.assertIn('"task_id":"task-', receipt_body)

                for _ in range(30):
                    await asyncio.sleep(0.05)
                    record = agent.async_task_store.get_by_work_item("wi-1")
                    if record and record["status"] in {"completed", "failed"}:
                        break

                self.assertIsNotNone(record)
                self.assertEqual(record["status"], "completed")
                self.assertEqual(record["response"]["task_id"], record["task_id"])
        finally:
            if old_skills is None:
                os.environ.pop("A2A_ASYNC_SKILLS", None)
            else:
                os.environ["A2A_ASYNC_SKILLS"] = old_skills


if __name__ == "__main__":
    unittest.main()
