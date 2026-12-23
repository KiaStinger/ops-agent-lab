"""Expose exactly the same observations to the agent and the CLI."""
import json

from investigate import investigate
from tools.base import BaseTool


class LabTool(BaseTool):
    name = "lab_diagnosis"
    description = ("Read backend-service scrape health, p95 and error ratio from Prometheus. "
                   "Use for ops-agent-lab. Report missing data explicitly. "
                   "These checks cannot establish root cause or alert duration.")

    def __init__(self, url):
        self.url = url

    def execute(self, **kwargs):
        return json.dumps(investigate(self.url), allow_nan=False)
