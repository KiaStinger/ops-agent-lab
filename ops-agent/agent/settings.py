"""Validated application configuration using Pydantic models.

Load and validate ``config.yaml`` once at startup.  All fields have sensible
defaults so the agent starts even when a section is missing from the file.

Usage::

    from agent.settings import load_config
    config = load_config()          # reads config.yaml from project root
    print(config.llm.provider)      # "groq" or "anthropic"
    print(config.agent.max_iterations)
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import yaml
from pydantic import BaseModel, Field


class LLMSettings(BaseModel):
    provider: str = "groq"
    model: str = "llama-3.3-70b-versatile"
    api_key_env: str = "GROQ_API_KEY"
    max_tokens: int = 4096
    system_prompt: str = ""


class OpenShiftSettings(BaseModel):
    api_url: str = ""
    token_env: str = "OPENSHIFT_TOKEN"
    default_project: str = "default"
    verify_ssl: bool = False


class PrometheusSettings(BaseModel):
    url: str = "http://localhost:9090"
    timeout: int = 30


class GrafanaSettings(BaseModel):
    url: str = "http://localhost:3000"
    api_key_env: str = "GRAFANA_API_KEY"


class JenkinsSettings(BaseModel):
    url: str = "http://localhost:8080"
    username: str = "admin"
    token_env: str = "JENKINS_TOKEN"


class AnsibleSettings(BaseModel):
    private_data_dir: str = "./ansible_data"
    inventory: str = "inventory/hosts.yml"


class AgentSettings(BaseModel):
    enable_legacy_tools: bool = False
    max_iterations: int = Field(default=20, ge=1, le=100)
    verbose: bool = True


class AppConfig(BaseModel):
    """Validated application configuration loaded from config.yaml."""

    llm: LLMSettings = Field(default_factory=LLMSettings)
    openshift: OpenShiftSettings = Field(default_factory=OpenShiftSettings)
    prometheus: PrometheusSettings = Field(default_factory=PrometheusSettings)
    grafana: GrafanaSettings = Field(default_factory=GrafanaSettings)
    jenkins: JenkinsSettings = Field(default_factory=JenkinsSettings)
    ansible: AnsibleSettings = Field(default_factory=AnsibleSettings)
    agent: AgentSettings = Field(default_factory=AgentSettings)


def load_config(path: str | Path = "config.yaml") -> AppConfig:
    """Load and validate configuration from a YAML file.

    Resolves *path* relative to the project root (two levels above this file)
    when it is not absolute.

    Args:
        path: Path to the config YAML file.

    Returns:
        Validated :class:`AppConfig`.  Missing keys use their defaults.

    Raises:
        FileNotFoundError: The config file does not exist.
        yaml.YAMLError: The file is not valid YAML.
        pydantic.ValidationError: A field value fails validation.
    """
    config_path = Path(path)
    if not config_path.is_absolute():
        config_path = Path(__file__).parent.parent / path

    if not config_path.exists():
        raise FileNotFoundError(
            f"Config file not found: {config_path}\n"
            "Copy config.example.yaml → config.yaml and fill in your API keys."
        )

    with open(config_path, encoding="utf-8") as f:
        raw: dict = yaml.safe_load(f) or {}

    return AppConfig(**raw)
