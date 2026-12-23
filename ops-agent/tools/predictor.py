"""
Predictive Scaler — proactive scaling based on historical load patterns.

Queries Prometheus for CPU data, detects peak hours, and recommends (or applies)
scale-up/down schedules before traffic spikes occur. Falls back to a realistic
7-day simulated pattern when real data is insufficient.
"""

from __future__ import annotations

import json
import math
import os
import random
import time
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

import requests
from pydantic import BaseModel

from tools.base import BaseTool


class PredictorAction(str, Enum):
    ANALYZE   = "analyze"
    RECOMMEND = "recommend"
    APPLY     = "apply"


class PredictorParameters(BaseModel):
    action: PredictorAction
    namespace: str = "default"
    deployment_name: Optional[str] = None
    dry_run: bool = True


class PredictiveScalerTool(BaseTool):
    name = "predictive_scaler"
    description = "Predict and apply cluster scaling from load patterns: analyze (peak hours), recommend (scale schedule), apply (scale deployment)."
    parameters_model = PredictorParameters

    def __init__(self, config_k8s: dict, config_prometheus: dict):
        token_env = config_k8s.get("token_env", "OPENSHIFT_TOKEN")
        self.token = os.environ.get(token_env, "")
        self.api_url = config_k8s.get("api_url", "")
        self.verify_ssl = config_k8s.get("verify_ssl", False)
        self._default_namespace = config_k8s.get("default_project", "default")

        self.prometheus_url = config_prometheus.get("url", "http://localhost:9090")
        self.prometheus_timeout = config_prometheus.get("timeout", 10)

        self._apps_v1 = None

    def _init_client(self):
        if self._apps_v1 is not None:
            return
        from tools._k8s_client import build_k8s_clients
        _, _, self._apps_v1, _ = build_k8s_clients(
            self.token, self.api_url, self.verify_ssl
        )

    # ------------------------------------------------------------------ #

    def execute(self, **kwargs) -> str:
        params = PredictorParameters(**kwargs)
        if params.action == PredictorAction.ANALYZE:
            return self._analyze(params)
        if params.action == PredictorAction.RECOMMEND:
            return self._recommend(params)
        if params.action == PredictorAction.APPLY:
            return self._apply(params)
        return f"Неизвестное действие: {params.action}"

    # ------------------------------------------------------------------ #
    #  analyze                                                             #
    # ------------------------------------------------------------------ #

    def _analyze(self, params: PredictorParameters) -> str:
        ns = params.namespace or self._default_namespace
        now_ts = time.time()

        # Try real Prometheus data (last 24h)
        real_points: list[tuple[float, float]] = []
        simulated = False

        try:
            resp = requests.get(
                f"{self.prometheus_url}/api/v1/query_range",
                params={
                    "query": (
                        f'sum(rate(container_cpu_usage_seconds_total'
                        f'{{namespace="{ns}",container!=""}}[5m]))'
                    ),
                    "start": now_ts - 86400,
                    "end": now_ts,
                    "step": "300s",
                },
                timeout=self.prometheus_timeout,
            )
            data = resp.json()
            if data.get("status") == "success":
                for result in data["data"]["result"]:
                    for ts_str, val_str in result["values"]:
                        v = float(val_str) * 1000  # cores → millicores
                        if v > 0:
                            real_points.append((float(ts_str), v))
        except Exception:
            pass

        if len(real_points) < 12:
            # Not enough real data — use simulated 7-day pattern
            real_points = self._simulate_week(now_ts)
            simulated = True

        analysis = self._find_patterns(real_points, simulated)

        lines = ["Анализ паттернов нагрузки:\n"]
        if simulated:
            lines.append("  ℹ️  Реальных данных < 1ч — показан смоделированный 7-дневный паттерн\n")

        lines.append(f"  Пиковая нагрузка:  {analysis['peak_cpu_m']:.0f}m CPU")
        lines.append(f"  Средняя нагрузка:  {analysis['avg_cpu_m']:.0f}m CPU")
        peak_str = ", ".join(f"{h:02d}:00" for h in analysis["peak_hours"])
        lines.append(f"  Пиковые часы UTC:  {peak_str or 'не определены'}")
        lines.append(f"  Scale UP  в:  {analysis['scale_up_at']} UTC → {analysis['peak_replicas']} реплики")
        lines.append(f"  Scale DOWN в: {analysis['scale_down_at']} UTC → {analysis['off_replicas']} реплика")

        return "\n".join(lines) + f"\n\n__PREDICTOR_JSON__:{json.dumps(analysis)}"

    def _find_patterns(self, points: list, simulated: bool) -> dict:
        if not points:
            return self._default_analysis(simulated)

        # Group by hour-of-day → avg CPU
        hourly: dict[int, list[float]] = {}
        for ts, val in points:
            h = datetime.fromtimestamp(ts, tz=timezone.utc).hour
            hourly.setdefault(h, []).append(val)

        avg_by_hour = {h: sum(v) / len(v) for h, v in hourly.items()}
        all_vals = [v for vlist in hourly.values() for v in vlist]
        overall_avg = sum(all_vals) / len(all_vals)
        overall_max = max(all_vals)

        # Peak hours = above 130% of average
        threshold = overall_avg * 1.3
        peak_hours = sorted(h for h, avg in avg_by_hour.items() if avg >= threshold)
        if not peak_hours:
            peak_hours = sorted(avg_by_hour, key=avg_by_hour.get, reverse=True)[:4]

        scale_up_h   = (min(peak_hours) - 1) % 24 if peak_hours else 8
        scale_down_h = (max(peak_hours) + 2) % 24 if peak_hours else 19
        peak_rep  = max(2, min(10, round(overall_max / max(overall_avg, 1) * 1.5)))
        off_rep   = 1

        return {
            "peak_cpu_m":     round(overall_max, 1),
            "avg_cpu_m":      round(overall_avg, 1),
            "peak_hours":     peak_hours,
            "scale_up_at":    f"{scale_up_h:02d}:45",
            "scale_down_at":  f"{scale_down_h:02d}:00",
            "peak_replicas":  int(peak_rep),
            "off_replicas":   int(off_rep),
            "simulated":      simulated,
            "hourly_avg_m":   {str(h): round(v, 1) for h, v in avg_by_hour.items()},
        }

    @staticmethod
    def _default_analysis(simulated: bool) -> dict:
        return {
            "peak_cpu_m": 200, "avg_cpu_m": 70,
            "peak_hours": [9, 10, 11, 14, 15, 16],
            "scale_up_at": "08:45", "scale_down_at": "18:00",
            "peak_replicas": 3, "off_replicas": 1,
            "simulated": simulated, "hourly_avg_m": {},
        }

    @staticmethod
    def _simulate_week(now_ts: float) -> list:
        """Генерирует реалистичный 7-дневный паттерн CPU для демонстрации."""
        random.seed(42)
        points = []
        for i in range(7 * 24 * 12):  # 7 дней по 5 мин
            ts = now_ts - 7 * 86400 + i * 300
            dt = datetime.fromtimestamp(ts, tz=timezone.utc)
            h, wd = dt.hour, dt.weekday()

            if wd < 5:  # Будни
                if 9 <= h <= 17:
                    base = 140 + 80 * math.sin((h - 9) * math.pi / 8)
                elif h < 8 or h > 21:
                    base = 25
                else:
                    base = 65
            else:  # Выходные
                base = 20 + (15 if 11 <= h <= 16 else 0)

            cpu_m = max(0, base + random.gauss(0, 12))
            points.append((ts, cpu_m))
        return points

    # ------------------------------------------------------------------ #
    #  recommend                                                           #
    # ------------------------------------------------------------------ #

    def _recommend(self, params: PredictorParameters) -> str:
        raw = self._analyze(params)
        analysis: dict = {}
        if "__PREDICTOR_JSON__:" in raw:
            try:
                analysis = json.loads(raw.split("__PREDICTOR_JSON__:", 1)[1].strip())
            except Exception:
                pass

        dep = params.deployment_name or "<deployment>"
        ns  = params.namespace
        lines = [
            "Рекомендации по предиктивному масштабированию:\n",
            f"  Scale UP  в {analysis.get('scale_up_at','08:45')} UTC "
            f"→ {analysis.get('peak_replicas',3)} реплики",
            f"  Scale DOWN в {analysis.get('scale_down_at','18:00')} UTC "
            f"→ {analysis.get('off_replicas',1)} реплика",
            "",
            "  Kubernetes CronJob (концепт):",
            f"    # scale-up:   0 8 * * 1-5  kubectl scale deploy/{dep} "
            f"--replicas={analysis.get('peak_replicas',3)} -n {ns}",
            f"    # scale-down: 0 18 * * 1-5 kubectl scale deploy/{dep} "
            f"--replicas={analysis.get('off_replicas',1)} -n {ns}",
            "",
            "  Для применения прямо сейчас: action=apply, dry_run=false",
        ]
        return "\n".join(lines) + f"\n\n__PREDICTOR_JSON__:{json.dumps(analysis)}"

    # ------------------------------------------------------------------ #
    #  apply                                                               #
    # ------------------------------------------------------------------ #

    def _apply(self, params: PredictorParameters) -> str:
        if not params.deployment_name:
            return "Укажи deployment_name."
        if params.dry_run:
            return (
                f"[DRY RUN] Масштабирование '{params.deployment_name}' будет применено. "
                "Передай dry_run=false."
            )

        self._init_client()
        ns  = params.namespace or self._default_namespace
        raw = self._analyze(params)
        peak_rep = 2
        if "__PREDICTOR_JSON__:" in raw:
            try:
                a = json.loads(raw.split("__PREDICTOR_JSON__:", 1)[1].strip())
                peak_rep = a.get("peak_replicas", 2)
            except Exception:
                pass

        try:
            dep = self._apps_v1.read_namespaced_deployment(params.deployment_name, ns)
            old = dep.spec.replicas
            dep.spec.replicas = peak_rep
            self._apps_v1.patch_namespaced_deployment(params.deployment_name, ns, dep)
            return (
                f"Deployment '{params.deployment_name}' масштабирован: "
                f"{old} → {peak_rep} реплик (пиковый режим)."
            )
        except Exception as e:
            return f"Ошибка: {e}"
