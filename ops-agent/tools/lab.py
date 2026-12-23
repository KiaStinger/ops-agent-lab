"""Expose exactly the same observations to the agent and the CLI."""
import json

from investigate import diagnose
from tools.base import BaseTool


class LabTool(BaseTool):
    name = "lab_diagnosis"
    description = ("Read backend-service scrape health, p95 and error ratio from Prometheus. "
                   "Use for ops-agent-lab. Report missing data explicitly. "
                   "Distinguish current values from alert.state. Never infer root cause from a threshold.")

    def __init__(self, url):
        self.url = url

    def execute(self, **kwargs):
        return json.dumps(diagnose(self.url), allow_nan=False)
