import html
import json
import logging
import os
import subprocess
import sys
import time
import webbrowser
from datetime import datetime, timezone

import requests

logger = logging.getLogger(__name__)


class HTMLReportGenerator:
    """
    Генератор HTML-отчётов для сессий AI DevOps Agent.
    Не регистрируется как tool — вызывается из AgentCore напрямую.
    """

    def __init__(
        self,
        output_dir: str = "./reports",
        prometheus_url: str = "http://localhost:9090",
        use_kubeconfig: bool = False,
    ):
        self.output_dir = output_dir
        self.prometheus_url = prometheus_url
        self.use_kubeconfig = use_kubeconfig

        self.actions: list[dict] = []
        self.zombies: list[dict] = []
        self.rightsizing: list[dict] = []
        self.incidents: list[dict] = []
        self.predictions: list[dict] = []
        self.runbooks: list[dict] = []
        self.oom_analyses: list[dict] = []
        self.cluster_snapshot: dict = {}

    def reset(self):
        self.actions = []
        self.zombies = []
        self.rightsizing = []
        self.incidents = []
        self.predictions = []
        self.runbooks = []
        self.oom_analyses = []
        self.cluster_snapshot = {}

    # ------------------------------------------------------------------ #
    #  Public API                                                          #
    # ------------------------------------------------------------------ #

    def record_action(self, tool_name: str, params: dict, result: str) -> str:
        """Parse embedded JSON markers from tool result and record the action.

        Tools embed structured data using ``__MARKER_JSON__:`` prefixes so the
        report can render rich tables and charts without extra API calls.
        """
        clean = result
        _MARKERS = [
            ("__ZOMBIES_JSON__:",       self.zombies,       "extend"),
            ("__RIGHTSIZING_JSON__:",   self.rightsizing,   "extend"),
            ("__INCIDENT_JSON__:",      self.incidents,     "extend"),
            ("__RUNBOOK_JSON__:",       self.runbooks,      "append"),
            ("__OOM_ANALYSIS_JSON__:",  self.oom_analyses,  "extend"),
        ]
        for marker, target, method in _MARKERS:
            if marker in clean:
                parts = clean.split(marker, 1)
                clean = parts[0].rstrip()
                try:
                    data = json.loads(parts[1].strip())
                    getattr(target, method)(data)
                except Exception as exc:
                    logger.warning("Failed to parse %s: %s", marker, exc)

        if "__PREDICTOR_JSON__:" in clean:
            parts = clean.split("__PREDICTOR_JSON__:", 1)
            clean = parts[0].rstrip()
            try:
                data = json.loads(parts[1].strip())
                if isinstance(data, dict):
                    self.predictions.append(data)
            except Exception as exc:
                logger.warning("Failed to parse __PREDICTOR_JSON__: %s", exc)

        self.actions.append({
            "tool": tool_name, "params": params,
            "result": clean, "time": datetime.now().strftime("%H:%M:%S"),
        })
        return clean

    def fetch_cluster_snapshot(self):
        self.cluster_snapshot = {
            "namespaces": [], "pods": [], "deployments": [], "services": [],
            "cpu_series": [], "mem_series": [],
            "prom_available": False, "k8s_available": False,
        }
        self._fetch_k8s()
        self._fetch_prometheus()

    def generate(self, task: str, model: str = "llama-3.3-70b-versatile") -> str:
        os.makedirs(self.output_dir, exist_ok=True)
        sid = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = os.path.join(self.output_dir, f"report_{sid}.html")
        with open(path, "w", encoding="utf-8") as f:
            f.write(self._render(task, model, sid))
        return os.path.abspath(path)

    def open_in_browser(self, path: str) -> None:
        """Open the report in the default browser (macOS: open, others: webbrowser)."""
        try:
            if sys.platform == "darwin":
                subprocess.run(["open", path], check=True)
            else:
                webbrowser.open(f"file://{path}")
        except Exception as exc:
            logger.warning("Could not open report in browser: %s", exc)

    # ------------------------------------------------------------------ #
    #  Data collection                                                     #
    # ------------------------------------------------------------------ #

    def _fetch_k8s(self):
        try:
            from kubernetes import client as k8s_client, config as k8s_config
            k8s_config.load_kube_config()
            core = k8s_client.CoreV1Api()
            apps = k8s_client.AppsV1Api()

            self.cluster_snapshot["namespaces"] = [
                ns.metadata.name for ns in core.list_namespace().items
            ]

            pods = []
            for p in core.list_pod_for_all_namespaces().items:
                restarts = sum(
                    (cs.restart_count or 0)
                    for cs in (p.status.container_statuses or [])
                )
                pods.append({
                    "namespace": p.metadata.namespace,
                    "name": p.metadata.name,
                    "phase": p.status.phase or "Unknown",
                    "age": self._age(p.metadata.creation_timestamp),
                    "node": p.spec.node_name or "",
                    "restarts": restarts,
                    "containers": len(p.spec.containers or []),
                })
            self.cluster_snapshot["pods"] = pods

            deps = []
            for d in apps.list_deployment_for_all_namespaces().items:
                deps.append({
                    "namespace": d.metadata.namespace,
                    "name": d.metadata.name,
                    "ready": d.status.ready_replicas or 0,
                    "desired": d.spec.replicas or 0,
                    "age": self._age(d.metadata.creation_timestamp),
                    "image": (
                        d.spec.template.spec.containers[0].image
                        if d.spec.template.spec.containers else ""
                    ),
                })
            self.cluster_snapshot["deployments"] = deps

            svcs = []
            for s in core.list_service_for_all_namespaces().items:
                svcs.append({
                    "namespace": s.metadata.namespace,
                    "name": s.metadata.name,
                    "type": s.spec.type or "ClusterIP",
                })
            self.cluster_snapshot["services"] = svcs
            self.cluster_snapshot["k8s_available"] = True

        except Exception:
            pass

    def _fetch_prometheus(self):
        now = time.time()
        start = now - 1800
        step = "60s"

        # Container-level metrics (cAdvisor/kubelet — доступны в managed K8s)
        cpu = self._prom_range(
            'rate(container_cpu_usage_seconds_total{container!="",namespace!="kube-system"}[5m])',
            start, now, step, scale=1000,
        )
        mem = self._prom_range(
            'container_memory_working_set_bytes{container!="",namespace!="kube-system"}',
            start, now, step, scale=1 / 1024 / 1024,
        )
        if cpu or mem:
            self.cluster_snapshot["cpu_series"] = cpu
            self.cluster_snapshot["mem_series"] = mem
            self.cluster_snapshot["prom_available"] = True

        # Application-level metrics (Flask / любое приложение с /metrics)
        app = self._fetch_app_metrics(now, start, step)
        if app:
            self.cluster_snapshot["app_metrics"] = app
            self.cluster_snapshot["prom_available"] = True

    def _fetch_app_metrics(self, now: float, start: float, step: str) -> dict:
        """Собирает метрики приложения: RPS, латентность, кэш, память."""
        result: dict = {}

        # RPS по эндпоинтам
        rps = self._prom_range(
            'rate(http_requests_total[5m])',
            start, now, step, scale=1,
        )
        if rps:
            result["rps_series"] = rps

        # Процент ошибок (5xx)
        errors = self._prom_range(
            'rate(http_requests_total{status=~"5.."}[5m])',
            start, now, step, scale=1,
        )
        if errors:
            result["error_series"] = errors

        # P95 латентность (мс)
        latency = self._prom_range(
            'histogram_quantile(0.95, rate(http_request_duration_seconds_bucket[5m])) * 1000',
            start, now, step, scale=1,
        )
        if latency:
            result["latency_series"] = latency

        # Память процесса (MiB)
        proc_mem = self._prom_range(
            'process_resident_memory_bytes / 1024 / 1024',
            start, now, step, scale=1,
        )
        if proc_mem:
            result["proc_mem_series"] = proc_mem

        # Скалярные текущие значения
        try:
            def _instant(q):
                r = requests.get(
                    f"{self.prometheus_url}/api/v1/query",
                    params={"query": q}, timeout=5,
                ).json()
                res = r.get("data", {}).get("result", [])
                return round(float(res[0]["value"][1]), 3) if res else None

            result["todos_total"]  = _instant("todos_total")
            result["cache_hits"]   = _instant("rate(redis_cache_hits_total[5m])")
            result["cache_misses"] = _instant("rate(redis_cache_misses_total[5m])")
            result["rps_now"]      = _instant("sum(rate(http_requests_total[1m]))")
        except Exception:
            pass

        return result

    def _prom_range(self, query, start, end, step, scale=1.0) -> list:
        try:
            resp = requests.get(
                f"{self.prometheus_url}/api/v1/query_range",
                params={"query": query, "start": start, "end": end, "step": step},
                timeout=5,
            )
            data = resp.json()
            if data.get("status") != "success":
                return []
            series = []
            for r in data["data"]["result"][:10]:
                m = r["metric"]
                label = m.get("pod") or m.get("container") or m.get("job") or "?"
                ns = m.get("namespace", "")
                if ns:
                    label = f"{ns}/{label}"
                pts = [
                    {"x": int(v[0]) * 1000, "y": round(float(v[1]) * scale, 2)}
                    for v in r["values"] if float(v[1]) > 0
                ]
                if pts:
                    series.append({"label": label, "data": pts})
            return series
        except Exception:
            return []

    # ------------------------------------------------------------------ #
    #  HTML rendering                                                      #
    # ------------------------------------------------------------------ #

    _PALETTE = [
        "#60a5fa", "#4ade80", "#f59e0b", "#f87171", "#a78bfa",
        "#34d399", "#fb923c", "#e879f9", "#22d3ee", "#fbbf24",
    ]

    def _render(self, task: str, model: str, sid: str) -> str:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        snap = self.cluster_snapshot
        pods = snap.get("pods", [])
        killed = len([z for z in self.zombies if z.get("killed")])

        running = len([p for p in pods if p["phase"] == "Running"])
        pending = len([p for p in pods if p["phase"] == "Pending"])
        failed  = len([p for p in pods if p["phase"] in ("Failed", "CrashLoopBackOff")])
        other   = len(pods) - running - pending - failed
        has_restarts = any(p["restarts"] > 0 for p in pods)

        cluster_html  = self._render_cluster()
        prom_html, prom_js = self._render_prometheus()
        app_html, app_js   = self._render_app_metrics()
        donut_js      = self._render_donut_js(running, pending, failed, other)
        restart_js    = self._render_restart_js(pods) if has_restarts else ""
        dep_bar_js    = self._render_dep_bar_js(snap.get("deployments", []))
        actions_html  = self._render_actions()
        zombies_html  = self._render_zombies()
        rs_html, rs_js = self._render_rightsizing()

        return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>DevOps Agent — {sid}</title>
<style>
:root{{
  --bg:#0a0f1e;--surface:#0f172a;--card:#131d32;--border:#1e2d45;
  --text:#e2e8f0;--muted:#64748b;--blue:#60a5fa;--green:#4ade80;
  --yellow:#f59e0b;--red:#f87171;--purple:#a78bfa;
}}
*{{box-sizing:border-box;margin:0;padding:0}}
body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;
  background:var(--bg);color:var(--text);min-height:100vh;font-size:14px}}

/* ── Header ── */
.hdr{{
  background:linear-gradient(135deg,#0d1f3c 0%,#0a0f1e 60%,#130d2e 100%);
  padding:2rem 2.5rem;border-bottom:1px solid var(--border);
  position:relative;overflow:hidden;
}}
.hdr::before{{
  content:'';position:absolute;inset:0;
  background:radial-gradient(ellipse at 20% 50%,rgba(96,165,250,.08) 0%,transparent 60%),
             radial-gradient(ellipse at 80% 20%,rgba(167,139,250,.06) 0%,transparent 50%);
  pointer-events:none;
}}
.hdr-inner{{max-width:1440px;margin:0 auto;position:relative}}
.hdr h1{{font-size:1.6rem;font-weight:700;
  background:linear-gradient(90deg,#60a5fa,#a78bfa);
  -webkit-background-clip:text;-webkit-text-fill-color:transparent;
  margin-bottom:.3rem}}
.hdr .meta{{color:var(--muted);font-size:.8rem;margin-bottom:.75rem}}
.task-pill{{
  display:inline-block;background:rgba(96,165,250,.1);
  border:1px solid rgba(96,165,250,.25);border-radius:8px;
  padding:.6rem 1rem;font-size:.88rem;color:#93c5fd;max-width:800px;
}}

/* ── Wrap ── */
.wrap{{max-width:1440px;margin:0 auto;padding:1.5rem 2rem}}

/* ── Stat cards ── */
.stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:.75rem;margin-bottom:1.5rem}}
.sc{{
  background:var(--card);border:1px solid var(--border);border-radius:12px;
  padding:1rem;text-align:center;position:relative;overflow:hidden;
  transition:transform .15s,box-shadow .15s;cursor:default;
}}
.sc:hover{{transform:translateY(-2px);box-shadow:0 8px 24px rgba(0,0,0,.4)}}
.sc::after{{content:'';position:absolute;top:0;left:0;right:0;height:2px;border-radius:2px 2px 0 0}}
.sc.blue::after{{background:var(--blue)}} .sc.green::after{{background:var(--green)}}
.sc.yellow::after{{background:var(--yellow)}} .sc.red::after{{background:var(--red)}}
.sc.purple::after{{background:var(--purple)}}
.sc .n{{font-size:2rem;font-weight:700;line-height:1;margin-bottom:.25rem}}
.sc.blue .n{{color:var(--blue)}} .sc.green .n{{color:var(--green)}}
.sc.yellow .n{{color:var(--yellow)}} .sc.red .n{{color:var(--red)}}
.sc.purple .n{{color:var(--purple)}}
.sc .l{{color:var(--muted);font-size:.72rem;text-transform:uppercase;letter-spacing:.04em}}

/* ── Sections ── */
.sec{{
  background:var(--card);border:1px solid var(--border);border-radius:14px;
  padding:1.25rem 1.5rem;margin-bottom:1.25rem;
}}
.sec-title{{
  font-size:.95rem;font-weight:600;color:var(--blue);
  margin-bottom:1rem;display:flex;align-items:center;gap:.5rem;
}}
.sec-title .ico{{font-size:1.1rem}}

/* ── Grid layouts ── */
.g2{{display:grid;grid-template-columns:1fr 1fr;gap:1.25rem}}
.g3{{display:grid;grid-template-columns:1fr 1fr 1fr;gap:1.25rem}}
.g12{{display:grid;grid-template-columns:1fr 2fr;gap:1.25rem}}
@media(max-width:900px){{.g2,.g3,.g12{{grid-template-columns:1fr}}}}

/* ── Tables ── */
.tbl-wrap{{overflow-x:auto}}
table{{width:100%;border-collapse:collapse;font-size:.8rem}}
th{{background:#0a0f1e;color:var(--muted);padding:.55rem .75rem;
  text-align:left;font-weight:500;white-space:nowrap;
  border-bottom:1px solid var(--border);text-transform:uppercase;font-size:.7rem;letter-spacing:.05em}}
td{{padding:.55rem .75rem;border-bottom:1px solid var(--border);vertical-align:middle}}
tbody tr:hover td{{background:rgba(255,255,255,.025)}}
tbody tr:last-child td{{border-bottom:none}}

/* ── Badges ── */
.ns-tag{{background:rgba(96,165,250,.12);color:#93c5fd;border:1px solid rgba(96,165,250,.2);
  padding:.1rem .45rem;border-radius:4px;font-size:.7rem;font-family:monospace;white-space:nowrap}}
.pill{{display:inline-flex;align-items:center;gap:.25rem;
  padding:.18rem .55rem;border-radius:999px;font-size:.72rem;font-weight:600}}
.pill::before{{content:'';width:6px;height:6px;border-radius:50%;flex-shrink:0}}
.pill.running{{background:rgba(74,222,128,.12);color:#4ade80}}
.pill.running::before{{background:#4ade80;box-shadow:0 0 6px #4ade80}}
.pill.pending{{background:rgba(245,158,11,.12);color:#f59e0b}}
.pill.pending::before{{background:#f59e0b}}
.pill.failed,.pill.error{{background:rgba(248,113,113,.12);color:#f87171}}
.pill.failed::before,.pill.error::before{{background:#f87171}}
.pill.unknown{{background:rgba(100,116,139,.12);color:var(--muted)}}
.pill.unknown::before{{background:var(--muted)}}
.pill.found{{background:rgba(245,158,11,.12);color:#f59e0b}}
.pill.found::before{{background:#f59e0b}}
.pill.killed{{background:rgba(248,113,113,.12);color:#f87171}}
.pill.killed::before{{background:#f87171}}

/* ── Chart containers ── */
.chart-box{{background:#0a0f1e;border:1px solid var(--border);border-radius:10px;
  padding:1rem;position:relative}}
canvas{{max-height:240px}}

/* ── Timeline actions ── */
.act{{background:#0a0f1e;border:1px solid var(--border);border-radius:8px;
  padding:.85rem 1rem;margin-bottom:.6rem}}
.act-hdr{{display:flex;align-items:center;gap:.6rem;margin-bottom:.4rem}}
.act-num{{background:var(--border);color:var(--muted);border-radius:50%;
  width:20px;height:20px;display:flex;align-items:center;justify-content:center;
  font-size:.65rem;flex-shrink:0;font-weight:700}}
.act-tool{{background:rgba(29,78,216,.3);color:#93c5fd;border:1px solid rgba(29,78,216,.4);
  padding:.1rem .45rem;border-radius:4px;font-size:.75rem;font-family:monospace}}
.act-time{{color:var(--muted);font-size:.7rem;margin-left:auto}}
.act-result{{color:var(--muted);font-size:.78rem;margin-top:.35rem;white-space:pre-wrap;word-break:break-word;line-height:1.5}}
details summary{{cursor:pointer;color:var(--blue);font-size:.75rem;margin-bottom:.35rem;user-select:none;list-style:none}}
details summary::-webkit-details-marker{{display:none}}
details summary::before{{content:'▸ ';font-size:.65rem}}
details[open] summary::before{{content:'▾ '}}
.code-block{{background:#020617;color:#a5f3fc;padding:.6rem .75rem;border-radius:6px;
  font-family:'SF Mono',Monaco,monospace;font-size:.72rem;overflow-x:auto;margin:.35rem 0;white-space:pre}}

/* ── Progress bar for health ── */
.dep-bar{{background:var(--border);border-radius:999px;height:6px;overflow:hidden;margin-top:.25rem}}
.dep-bar-fill{{height:100%;border-radius:999px;transition:width .4s}}

/* ── Misc ── */
.empty{{color:var(--muted);font-style:italic;font-size:.82rem;padding:.5rem 0}}
.restart-warn{{color:var(--yellow);font-weight:600}}
.restart-crit{{color:var(--red);font-weight:700}}
.save-pct{{color:var(--green);font-weight:600}}
.section-divider{{border:none;border-top:1px solid var(--border);margin:1.25rem 0}}
</style>
</head>
<body>

<!-- HEADER -->
<div class="hdr">
<div class="hdr-inner">
  <h1>AI DevOps Agent</h1>
  <div class="meta">Сессия {html.escape(sid)} &nbsp;·&nbsp; {html.escape(model)} &nbsp;·&nbsp; {html.escape(now)}</div>
  <div class="task-pill">{html.escape(task)}</div>
</div>
</div>

<div class="wrap">

<!-- STAT CARDS -->
<div class="stats">
  <div class="sc blue"><div class="n">{len(self.actions)}</div><div class="l">Вызовов tools</div></div>
  <div class="sc green"><div class="n">{running}</div><div class="l">Подов Running</div></div>
  <div class="sc {'red' if pending else 'green'}"><div class="n">{pending}</div><div class="l">Подов Pending</div></div>
  <div class="sc {'red' if failed else 'green'}"><div class="n">{failed}</div><div class="l">Подов Failed</div></div>
  <div class="sc blue"><div class="n">{len(snap.get('namespaces',[]))}</div><div class="l">Namespaces</div></div>
  <div class="sc blue"><div class="n">{len(snap.get('deployments',[]))}</div><div class="l">Deployments</div></div>
  <div class="sc {'red' if self.zombies else 'green'}"><div class="n">{len(self.zombies)}</div><div class="l">Zombie-ресурсов</div></div>
  <div class="sc purple"><div class="n">{len(self.rightsizing)}</div><div class="l">Right-sizing rec.</div></div>
</div>

<!-- CLUSTER OVERVIEW -->
{cluster_html}

<!-- APP METRICS -->
{app_html}

<!-- PROMETHEUS METRICS -->
{prom_html}

<!-- OOM ANALYSIS -->
{self._render_oom()}

<!-- INCIDENTS -->
{self._render_incidents()}

<!-- PREDICTIVE SCALER -->
{self._render_predictor()}

<!-- RUNBOOK -->
{self._render_runbook()}

<!-- TIMELINE -->
<div class="sec">
  <div class="sec-title"><span class="ico">📋</span> Timeline действий агента</div>
  {actions_html or '<p class="empty">Нет вызовов инструментов в этой сессии.</p>'}
</div>

<!-- ZOMBIES -->
{zombies_html}

<!-- RIGHT-SIZING -->
{rs_html}

</div><!-- /wrap -->

<!-- SCRIPTS -->
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/chartjs-adapter-date-fns@3/dist/chartjs-adapter-date-fns.bundle.min.js"></script>
<script>
Chart.defaults.color='#64748b';
Chart.defaults.borderColor='#1e2d45';
Chart.defaults.font.family="-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif";
</script>
{donut_js}
{restart_js}
{dep_bar_js}
{app_js}
{prom_js}
{rs_js}
</body>
</html>"""

    # ──────────────────────────────────────────────
    #  Cluster section
    # ──────────────────────────────────────────────

    def _render_cluster(self) -> str:
        snap = self.cluster_snapshot
        if not snap.get("k8s_available"):
            return ""

        pods = snap.get("pods", [])
        deps = snap.get("deployments", [])

        user_pods = sorted(
            [p for p in pods if p["namespace"] != "kube-system"],
            key=lambda x: (x["namespace"], x["name"]),
        )
        sys_count = len([p for p in pods if p["namespace"] == "kube-system"])

        # Pod rows
        pod_rows = ""
        for p in user_pods:
            phase = p["phase"]
            pill_cls = phase.lower() if phase.lower() in ("running","pending","failed") else "unknown"
            r = p["restarts"]
            r_cls = "restart-crit" if r >= 5 else "restart-warn" if r > 0 else ""
            r_txt = f'<span class="{r_cls}">{r}</span>' if r > 0 else "0"
            pod_rows += f"""<tr>
<td><span class="ns-tag">{html.escape(p['namespace'])}</span></td>
<td style="font-family:monospace;font-size:.75rem">{html.escape(p['name'])}</td>
<td><span class="pill {pill_cls}">{html.escape(phase)}</span></td>
<td>{r_txt}</td>
<td>{html.escape(p['containers'].__str__())}</td>
<td>{html.escape(p['age'])}</td>
</tr>"""

        # Deployment rows
        dep_rows = ""
        for d in sorted([x for x in deps if x["namespace"] != "kube-system"],
                        key=lambda x: (x["namespace"], x["name"])):
            ok = d["ready"] >= d["desired"] if d["desired"] > 0 else False
            pct = int(d["ready"] / d["desired"] * 100) if d["desired"] else 0
            color = "#4ade80" if ok else "#f59e0b" if pct > 0 else "#f87171"
            img = d.get("image","").split("/")[-1][:30]
            dep_rows += f"""<tr>
<td><span class="ns-tag">{html.escape(d['namespace'])}</span></td>
<td style="font-family:monospace;font-size:.75rem">{html.escape(d['name'])}</td>
<td>
  <span style="color:{color};font-weight:600">{d['ready']}/{d['desired']}</span>
  <div class="dep-bar"><div class="dep-bar-fill" style="width:{pct}%;background:{color}"></div></div>
</td>
<td style="color:var(--muted);font-size:.72rem">{html.escape(img)}</td>
<td>{html.escape(d['age'])}</td>
</tr>"""

        sys_note = f'<p class="empty" style="margin-top:.5rem">+ {sys_count} подов kube-system скрыты</p>' if sys_count else ""

        charts_row = """
<div class="g2" style="margin-bottom:1.25rem">
  <div class="chart-box"><canvas id="podDonut"></canvas></div>
  <div class="chart-box"><canvas id="depBarChart"></canvas></div>
</div>"""

        has_restarts = any(p["restarts"] > 0 for p in user_pods)
        if has_restarts:
            charts_row += '<div class="chart-box" style="margin-bottom:1.25rem"><canvas id="restartChart"></canvas></div>'

        ns_tags = " ".join(
            f'<span class="ns-tag">{html.escape(ns)}</span>'
            for ns in snap.get("namespaces", [])
        )

        return f"""
<div class="sec">
  <div class="sec-title"><span class="ico">🗂</span> Обзор кластера</div>
  <p style="color:var(--muted);font-size:.8rem;margin-bottom:1rem">Namespaces: {ns_tags}</p>
  {charts_row}
  <div class="g2">
    <div>
      <p style="color:var(--muted);font-size:.75rem;font-weight:600;text-transform:uppercase;letter-spacing:.05em;margin-bottom:.5rem">Deployments</p>
      <div class="tbl-wrap"><table>
        <thead><tr><th>Namespace</th><th>Имя</th><th>Готово</th><th>Image</th><th>Возраст</th></tr></thead>
        <tbody>{dep_rows or '<tr><td colspan="5" class="empty">Нет deployments</td></tr>'}</tbody>
      </table></div>
    </div>
    <div>
      <p style="color:var(--muted);font-size:.75rem;font-weight:600;text-transform:uppercase;letter-spacing:.05em;margin-bottom:.5rem">Поды</p>
      <div class="tbl-wrap"><table>
        <thead><tr><th>Namespace</th><th>Имя</th><th>Статус</th><th>Рестарты</th><th>Ctr</th><th>Возраст</th></tr></thead>
        <tbody>{pod_rows or '<tr><td colspan="6" class="empty">Нет подов</td></tr>'}</tbody>
      </table></div>
      {sys_note}
    </div>
  </div>
</div>"""

    def _render_donut_js(self, running, pending, failed, other) -> str:
        if running + pending + failed + other == 0:
            return ""
        data = [running, pending, failed, other]
        labels = ["Running", "Pending", "Failed", "Other"]
        colors = ["#4ade80", "#f59e0b", "#f87171", "#64748b"]
        return f"""<script>
new Chart(document.getElementById('podDonut'),{{
  type:'doughnut',
  data:{{labels:{json.dumps(labels)},datasets:[{{
    data:{json.dumps(data)},
    backgroundColor:{json.dumps(colors)},
    borderColor:'#0a0f1e',borderWidth:3,hoverOffset:6
  }}]}},
  options:{{
    cutout:'65%',
    plugins:{{
      legend:{{position:'right',labels:{{color:'#94a3b8',boxWidth:12,padding:12}}}},
      title:{{display:true,text:'Статусы подов',color:'#60a5fa',font:{{size:13}}}}
    }}
  }}
}});
</script>"""

    def _render_restart_js(self, pods: list) -> str:
        top = sorted(
            [p for p in pods if p["restarts"] > 0 and p["namespace"] != "kube-system"],
            key=lambda x: x["restarts"], reverse=True
        )[:10]
        if not top:
            return ""
        labels = [f"{p['namespace']}/{p['name']}"[-30:] for p in top]
        values = [p["restarts"] for p in top]
        colors = ["#f87171" if v >= 5 else "#f59e0b" for v in values]
        return f"""<script>
new Chart(document.getElementById('restartChart'),{{
  type:'bar',
  data:{{labels:{json.dumps(labels)},datasets:[{{
    label:'Рестарты',data:{json.dumps(values)},
    backgroundColor:{json.dumps(colors)},borderRadius:4,borderSkipped:false
  }}]}},
  options:{{
    indexAxis:'y',
    plugins:{{
      legend:{{display:false}},
      title:{{display:true,text:'Рестарты подов (топ {len(top)})',color:'#60a5fa',font:{{size:13}}}}
    }},
    scales:{{
      x:{{ticks:{{color:'#64748b'}},grid:{{color:'#1e2d45'}}}},
      y:{{ticks:{{color:'#94a3b8',font:{{size:10}}}},grid:{{display:false}}}}
    }}
  }}
}});
</script>"""

    def _render_dep_bar_js(self, deps: list) -> str:
        user_deps = [d for d in deps if d["namespace"] != "kube-system"]
        if not user_deps:
            return ""
        labels = [d["name"][:20] for d in user_deps]
        ready   = [d["ready"] for d in user_deps]
        desired = [d["desired"] for d in user_deps]
        return f"""<script>
new Chart(document.getElementById('depBarChart'),{{
  type:'bar',
  data:{{labels:{json.dumps(labels)},datasets:[
    {{label:'Desired',data:{json.dumps(desired)},backgroundColor:'rgba(96,165,250,.25)',borderColor:'#60a5fa',borderWidth:1,borderRadius:4}},
    {{label:'Ready',  data:{json.dumps(ready)},  backgroundColor:'rgba(74,222,128,.6)', borderColor:'#4ade80', borderWidth:1,borderRadius:4}}
  ]}},
  options:{{
    plugins:{{
      legend:{{labels:{{color:'#94a3b8',boxWidth:12}}}},
      title:{{display:true,text:'Replicas: Desired vs Ready',color:'#60a5fa',font:{{size:13}}}}
    }},
    scales:{{
      x:{{ticks:{{color:'#94a3b8'}},grid:{{color:'#1e2d45'}}}},
      y:{{ticks:{{color:'#64748b',stepSize:1}},grid:{{color:'#1e2d45'}}}}
    }}
  }}
}});
</script>"""

    # ──────────────────────────────────────────────
    #  App metrics (Flask/app-level Prometheus)
    # ──────────────────────────────────────────────

    def _render_app_metrics(self) -> tuple[str, str]:
        app = self.cluster_snapshot.get("app_metrics", {})
        if not app:
            return "", ""

        # Scalar KPI cards
        todos   = app.get("todos_total")
        rps     = app.get("rps_now")
        hits    = app.get("cache_hits") or 0
        misses  = app.get("cache_misses") or 0
        hit_pct = round(hits / (hits + misses) * 100, 1) if (hits + misses) > 0 else None

        cards = f"""
<div class="stats" style="margin-bottom:1rem">
  {'<div class="sc green"><div class="n">' + str(int(todos)) + '</div><div class="l">Задач в БД</div></div>' if todos is not None else ''}
  {'<div class="sc blue"><div class="n">' + str(round(rps, 2)) + '</div><div class="l">Запросов/сек</div></div>' if rps is not None else ''}
  {'<div class="sc ' + ('green" ><div class="n">' + str(hit_pct) + '%') + '</div><div class="l">Cache hit rate</div></div>' if hit_pct is not None else ''}
</div>"""

        # Charts
        chart_ids = []
        datasets_js = []

        def _series_to_js(series, canvas_id, title, unit, color):
            if not series:
                return ""
            ds = []
            for i, s in enumerate(series[:5]):
                c = self._PALETTE[i % len(self._PALETTE)]
                ds.append(json.dumps({
                    "label": s["label"],
                    "data": s["data"],
                    "borderColor": c,
                    "backgroundColor": c + "18",
                    "borderWidth": 1.5,
                    "pointRadius": 0,
                    "fill": False,
                    "tension": 0.3,
                }))
            chart_ids.append(canvas_id)
            return f"""new Chart(document.getElementById('{canvas_id}'),{{
  type:'line',
  data:{{datasets:[{','.join(ds)}]}},
  options:{{responsive:true,animation:false,
    interaction:{{mode:'index',intersect:false}},
    plugins:{{
      legend:{{labels:{{color:'#94a3b8',boxWidth:10,font:{{size:10}}}}}},
      title:{{display:true,text:'{title}',color:'#60a5fa',font:{{size:13}}}}
    }},
    scales:{{
      x:{{type:'time',time:{{unit:'minute',displayFormats:{{minute:'HH:mm'}}}},
           ticks:{{color:'#64748b',maxTicksLimit:6}},grid:{{color:'#1e2d45'}}}},
      y:{{ticks:{{color:'#64748b',callback:v=>v+' {unit}'}},grid:{{color:'#1e2d45'}}}}
    }}
  }}
}});"""

        js_parts = []
        js_parts.append(_series_to_js(app.get("rps_series"), "rpsChart", "Запросы/сек (RPS)", "req/s", "#60a5fa"))
        js_parts.append(_series_to_js(app.get("latency_series"), "latChart", "P95 Латентность (мс)", "ms", "#f59e0b"))
        js_parts.append(_series_to_js(app.get("proc_mem_series"), "memProcChart", "Память процесса (MiB)", "Mi", "#a78bfa"))

        if not chart_ids:
            return "", ""

        canvases = "".join(
            f'<div class="chart-box"><canvas id="{cid}"></canvas></div>'
            for cid in chart_ids
        )
        grid_cls = "charts2" if len(chart_ids) >= 2 else "charts1"

        section = f"""
<div class="sec">
  <div class="sec-title"><span class="ico">🚀</span> Метрики приложения (последние 30 мин)</div>
  {cards}
  <div class="{grid_cls}">{canvases}</div>
</div>"""

        full_js = "<script>" + "\n".join(p for p in js_parts if p) + "</script>"
        return section, full_js

    # ──────────────────────────────────────────────
    #  Prometheus section
    # ──────────────────────────────────────────────

    def _render_prometheus(self) -> tuple[str, str]:
        snap = self.cluster_snapshot
        if not snap.get("prom_available"):
            return (
                '<div class="sec"><div class="sec-title"><span class="ico">📊</span> Метрики (Prometheus)</div>'
                '<p class="empty">Prometheus недоступен или нет данных по контейнерам.</p></div>',
                ""
            )
        cpu_js = self._line_chart_js("cpuLine", snap.get("cpu_series",[]), "CPU Usage (30 мин)", "m")
        mem_js = self._line_chart_js("memLine", snap.get("mem_series",[]), "Memory Usage (30 мин)", "Mi")
        section = """
<div class="sec">
  <div class="sec-title"><span class="ico">📊</span> Метрики (Prometheus — последние 30 мин)</div>
  <div class="g2">
    <div class="chart-box"><canvas id="cpuLine"></canvas></div>
    <div class="chart-box"><canvas id="memLine"></canvas></div>
  </div>
</div>"""
        return section, f"<script>{cpu_js}\n{mem_js}</script>"

    def _line_chart_js(self, canvas_id: str, series: list, title: str, unit: str) -> str:
        if not series:
            return f'try{{document.getElementById("{canvas_id}").closest(".chart-box").innerHTML=\'<p class="empty">Нет данных</p>\'}}catch(e){{}}'
        datasets = []
        for i, s in enumerate(series):
            c = self._PALETTE[i % len(self._PALETTE)]
            datasets.append({
                "label": s["label"],
                "data": s["data"],
                "borderColor": c,
                "backgroundColor": c + "18",
                "borderWidth": 1.5,
                "pointRadius": 0,
                "fill": True,
                "tension": 0.4,
            })
        return f"""new Chart(document.getElementById('{canvas_id}'),{{
  type:'line',
  data:{{datasets:{json.dumps(datasets)}}},
  options:{{
    responsive:true,animation:false,
    interaction:{{mode:'index',intersect:false}},
    plugins:{{
      legend:{{labels:{{color:'#94a3b8',boxWidth:10,font:{{size:10}}}}}},
      title:{{display:true,text:'{title}',color:'#60a5fa',font:{{size:13}}}}
    }},
    scales:{{
      x:{{type:'time',time:{{unit:'minute',displayFormats:{{minute:'HH:mm'}}}},
           ticks:{{color:'#64748b',maxTicksLimit:6}},grid:{{color:'#1e2d45'}}}},
      y:{{ticks:{{color:'#64748b',callback:(v)=>v+' {unit}'}},grid:{{color:'#1e2d45'}}}}
    }}
  }}
}});"""

    # ──────────────────────────────────────────────
    #  OOM Analysis
    # ──────────────────────────────────────────────

    def _render_oom(self) -> str:
        if not self.oom_analyses:
            return ""

        risk_color = {"LOW": "#4ade80", "MEDIUM": "#f59e0b", "HIGH": "#f87171"}
        risk_bg    = {"LOW": "rgba(74,222,128,.1)", "MEDIUM": "rgba(245,158,11,.1)", "HIGH": "rgba(248,113,113,.1)"}

        cards = ""
        chart_js_parts = []

        for i, a in enumerate(self.oom_analyses):
            rl    = a.get("risk_level", "LOW")
            col   = risk_color.get(rl, "#94a3b8")
            bg    = risk_bg.get(rl, "rgba(148,163,184,.1)")
            recs  = a.get("recommendations", [])
            rec_html = "".join(f'<li style="margin-bottom:.25rem">{html.escape(r)}</li>' for r in recs)
            series = a.get("mem_series_mi", [])

            cards += f"""
<div style="background:{bg};border:1px solid {col}33;border-radius:10px;padding:1.25rem;margin-bottom:1rem">
  <div style="display:flex;align-items:center;gap:.75rem;margin-bottom:.75rem;flex-wrap:wrap">
    <span style="font-family:monospace;font-weight:600;color:var(--text)">{html.escape(a.get('pod',''))}</span>
    <span style="color:var(--muted);font-size:.8rem">container: {html.escape(a.get('container',''))}</span>
    <span style="margin-left:auto;background:{bg};color:{col};border:1px solid {col};
      padding:.2rem .7rem;border-radius:999px;font-size:.75rem;font-weight:600">
      {html.escape(rl)} RISK
    </span>
  </div>
  <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:.75rem;margin-bottom:1rem">
    <div style="background:#0a0f1e;border-radius:8px;padding:.75rem;text-align:center">
      <div style="font-size:1.4rem;font-weight:700;color:var(--red)">{a.get('limit_mi',0)}Mi</div>
      <div style="color:var(--muted);font-size:.72rem">Текущий limit</div>
    </div>
    <div style="background:#0a0f1e;border-radius:8px;padding:.75rem;text-align:center">
      <div style="font-size:1.4rem;font-weight:700;color:var(--yellow)">{a.get('peak_mi',0)}Mi</div>
      <div style="color:var(--muted);font-size:.72rem">Пик потребления</div>
    </div>
    <div style="background:#0a0f1e;border-radius:8px;padding:.75rem;text-align:center">
      <div style="font-size:1.4rem;font-weight:700;color:var(--green)">{a.get('recommended_mi',0)}Mi</div>
      <div style="color:var(--muted);font-size:.72rem">Рекомендованный (+{a.get('increase_pct',0)}%)</div>
    </div>
    <div style="background:#0a0f1e;border-radius:8px;padding:.75rem;text-align:center">
      <div style="font-size:1.4rem;font-weight:700;color:var(--red)">{a.get('restarts',0)}</div>
      <div style="color:var(--muted);font-size:.72rem">Рестартов</div>
    </div>
  </div>
  <p style="color:var(--text);font-size:.82rem;margin-bottom:.75rem">{html.escape(a.get('pattern_label',''))}</p>
  <p style="color:{col};font-size:.82rem;margin-bottom:.75rem">{html.escape(a.get('risk_desc',''))}</p>
  {'<div class="chart-box" style="margin-bottom:.75rem"><canvas id="oomChart' + str(i) + '"></canvas></div>' if series else ''}
  <div style="font-size:.78rem;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.05em;margin-bottom:.4rem">Рекомендации</div>
  <ul style="padding-left:1.25rem;color:var(--muted);font-size:.8rem;line-height:1.7">{rec_html}</ul>
</div>"""

            if series:
                limit_line = [a.get("limit_mi", 0)] * len(series)
                js = f"""new Chart(document.getElementById('oomChart{i}'),{{
  type:'line',
  data:{{datasets:[
    {{label:'Memory (Mi)',data:{json.dumps(series)},borderColor:'#f87171',backgroundColor:'rgba(248,113,113,.15)',borderWidth:2,pointRadius:0,fill:true,tension:.3}},
    {{label:'Limit ({a.get("limit_mi",0)}Mi)',data:{json.dumps(limit_line)},borderColor:'#f59e0b',borderDash:[6,3],borderWidth:1.5,pointRadius:0,fill:false}}
  ]}},
  options:{{responsive:true,animation:false,
    plugins:{{legend:{{labels:{{color:'#94a3b8',boxWidth:10}}}},
      title:{{display:true,text:'Memory usage vs Limit — последний час',color:'#60a5fa',font:{{size:12}}}}}},
    scales:{{
      x:{{ticks:{{color:'#64748b',maxTicksLimit:6,callback:(v,i)=>i%5===0?i+' мин':''}},grid:{{color:'#1e2d45'}}}},
      y:{{ticks:{{color:'#64748b',callback:v=>v+'Mi'}},grid:{{color:'#1e2d45'}}}}
    }}
  }}
}});"""
                chart_js_parts.append(js)

        charts_script = f"<script>{''.join(chart_js_parts)}</script>" if chart_js_parts else ""

        return f"""<div class="sec">
  <div class="sec-title"><span class="ico">🧠</span> OOM Analysis ({len(self.oom_analyses)} контейнер(ов))</div>
  {cards}
</div>
{charts_script}"""

    # ──────────────────────────────────────────────
    #  Incidents
    # ──────────────────────────────────────────────

    def _render_incidents(self) -> str:
        if not self.incidents:
            return ""

        sev_color = {"critical": "var(--red)", "warning": "var(--yellow)"}
        sev_ico   = {"critical": "🔴", "warning": "⚠️"}

        rows = ""
        for inc in self.incidents:
            t    = inc.get("type", "Unknown")
            sev  = inc.get("severity", "warning")
            col  = sev_color.get(sev, "var(--muted)")
            ico  = sev_ico.get(sev, "ℹ️")
            pod  = inc.get("pod") or inc.get("resource", "–")
            ctr  = inc.get("container") or "–"
            msg  = (inc.get("message") or "")[:120]
            rst  = inc.get("restarts", 0)
            ts   = (inc.get("timestamp") or "")[:19].replace("T", " ")

            # Correlation sub-table (from correlate action)
            if "k8s_events" in inc:
                evts = inc["k8s_events"][:3]
                evt_rows = "".join(
                    f'<tr><td style="color:var(--muted);font-size:.72rem">'
                    f'{html.escape(e.get("reason",""))} ×{e.get("count",1)}: '
                    f'{html.escape((e.get("message",""))[:80])}</td></tr>'
                    for e in evts if "error" not in e
                )
                prom = inc.get("prometheus", {})
                prom_str = ""
                if "cpu_avg_m" in prom:
                    prom_str = f' CPU avg {prom["cpu_avg_m"]}m/max {prom["cpu_max_m"]}m'
                if "mem_avg_mi" in prom:
                    prom_str += f' | Mem avg {prom["mem_avg_mi"]}Mi/max {prom["mem_max_mi"]}Mi'
                rows += f"""<tr>
<td colspan="6" style="padding:0">
  <table style="width:100%;background:#060d18">
    <tr>
      <td style="padding:.5rem .75rem;font-weight:600;color:{col}">{ico} Correlation: {html.escape(pod)}</td>
      <td style="color:var(--muted);font-size:.75rem">{html.escape(prom_str)}</td>
    </tr>
    {evt_rows}
  </table>
</td></tr>"""
                continue

            rows += f"""<tr>
<td style="color:{col};font-weight:600">{ico} {html.escape(t)}</td>
<td style="font-family:monospace;font-size:.75rem">{html.escape(pod)}</td>
<td>{html.escape(ctr)}</td>
<td style="{'color:var(--red);font-weight:700' if rst >= 5 else 'color:var(--yellow)' if rst > 0 else ''}">{rst}</td>
<td style="color:var(--muted);font-size:.75rem">{html.escape(ts)}</td>
<td style="color:var(--muted);font-size:.75rem">{html.escape(msg)}</td>
</tr>"""

        return f"""<div class="sec">
  <div class="sec-title"><span class="ico">🚨</span> Инциденты ({len(self.incidents)})</div>
  <div class="tbl-wrap"><table>
    <thead><tr>
      <th>Тип</th><th>Pod</th><th>Container</th>
      <th>Рестарты</th><th>Время</th><th>Описание</th>
    </tr></thead>
    <tbody>{rows}</tbody>
  </table></div>
</div>"""

    # ──────────────────────────────────────────────
    #  Predictive scaler
    # ──────────────────────────────────────────────

    def _render_predictor(self) -> str:
        if not self.predictions:
            return ""

        pred = self.predictions[-1]  # последний анализ
        hourly = pred.get("hourly_avg_m", {})
        simulated = pred.get("simulated", False)

        # Build 24-hour chart data (fill missing hours with 0)
        hours  = [str(h) for h in range(24)]
        values = [round(hourly.get(str(h), 0), 1) for h in range(24)]
        peak_hours = pred.get("peak_hours", [])
        colors = [
            "rgba(248,113,113,.8)" if h in peak_hours else "rgba(96,165,250,.5)"
            for h in range(24)
        ]

        sim_note = '<p style="color:var(--yellow);font-size:.78rem;margin-bottom:.75rem">⚠️ Смоделированный паттерн (реальных данных &lt; 1 часа)</p>' if simulated else ""

        return f"""<div class="sec">
  <div class="sec-title"><span class="ico">🔮</span> Предиктивное масштабирование</div>
  {sim_note}
  <div class="g2" style="margin-bottom:1rem">
    <div class="chart-box"><canvas id="predHourly"></canvas></div>
    <div style="display:flex;flex-direction:column;gap:.75rem;justify-content:center">
      <div class="sc blue" style="text-align:left;padding:1rem">
        <div style="font-size:.72rem;color:var(--muted);text-transform:uppercase;margin-bottom:.25rem">Scale UP</div>
        <div style="font-size:1.4rem;font-weight:700;color:var(--green)">{html.escape(pred.get('scale_up_at','–'))} UTC</div>
        <div style="color:var(--muted);font-size:.8rem">→ {pred.get('peak_replicas','?')} реплики</div>
      </div>
      <div class="sc blue" style="text-align:left;padding:1rem">
        <div style="font-size:.72rem;color:var(--muted);text-transform:uppercase;margin-bottom:.25rem">Scale DOWN</div>
        <div style="font-size:1.4rem;font-weight:700;color:var(--blue)">{html.escape(pred.get('scale_down_at','–'))} UTC</div>
        <div style="color:var(--muted);font-size:.8rem">→ {pred.get('off_replicas','?')} реплика</div>
      </div>
      <div class="sc blue" style="text-align:left;padding:1rem">
        <div style="font-size:.72rem;color:var(--muted);text-transform:uppercase;margin-bottom:.25rem">Пиковая нагрузка</div>
        <div style="font-size:1.4rem;font-weight:700;color:var(--yellow)">{pred.get('peak_cpu_m','?')}m CPU</div>
        <div style="color:var(--muted);font-size:.8rem">avg {pred.get('avg_cpu_m','?')}m</div>
      </div>
    </div>
  </div>
  <script>
  new Chart(document.getElementById('predHourly'),{{
    type:'bar',
    data:{{
      labels:{json.dumps([f'{h:02d}:00' for h in range(24)])},
      datasets:[{{
        label:'CPU avg (m)',
        data:{json.dumps(values)},
        backgroundColor:{json.dumps(colors)},
        borderRadius:4,borderSkipped:false
      }}]
    }},
    options:{{
      responsive:true,
      plugins:{{
        legend:{{display:false}},
        title:{{display:true,text:'Средняя нагрузка по часам (UTC) — красный = пик',color:'#60a5fa',font:{{size:13}}}}
      }},
      scales:{{
        x:{{ticks:{{color:'#64748b',font:{{size:10}}}},grid:{{color:'#1e2d45'}}}},
        y:{{ticks:{{color:'#64748b',callback:v=>v+'m'}},grid:{{color:'#1e2d45'}}}}
      }}
    }}
  }});
  </script>
</div>"""

    # ──────────────────────────────────────────────
    #  Runbook
    # ──────────────────────────────────────────────

    def _render_runbook(self) -> str:
        if not self.runbooks:
            return ""

        sections_html = ""
        for rb in self.runbooks:
            title     = html.escape(rb.get("title", "Runbook"))
            gen_at    = html.escape(rb.get("generated_at", "")[:19].replace("T", " "))
            commands  = rb.get("commands", [])
            sects     = rb.get("sections", {})
            prevention = sects.get("prevention", [])

            cmd_html = "".join(
                f'<div class="code-block">$ {html.escape(c)}</div>'
                for c in commands
            )
            prev_html = "".join(
                f'<li style="margin-bottom:.3rem;color:var(--muted)">{html.escape(p)}</li>'
                for p in prevention
            )

            sections_html += f"""
<div style="background:#060d18;border:1px solid var(--border);border-radius:10px;padding:1.25rem;margin-bottom:1rem">
  <div style="font-weight:600;color:var(--text);margin-bottom:.25rem">{title}</div>
  <div style="color:var(--muted);font-size:.75rem;margin-bottom:1rem">Сгенерирован: {gen_at}</div>
  <div style="font-size:.8rem;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.05em;margin-bottom:.4rem">Команды диагностики</div>
  {cmd_html}
  {'<div style="font-size:.8rem;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.05em;margin:.75rem 0 .4rem">Превентивные меры</div><ul style="padding-left:1.25rem">' + prev_html + '</ul>' if prevention else ''}
</div>"""

        return f"""<div class="sec">
  <div class="sec-title"><span class="ico">📖</span> Runbook ({len(self.runbooks)})</div>
  {sections_html}
</div>"""

    # ──────────────────────────────────────────────
    #  Actions timeline
    # ──────────────────────────────────────────────

    def _render_actions(self) -> str:
        parts = []
        for i, a in enumerate(self.actions, 1):
            p_str = html.escape(json.dumps(a["params"], ensure_ascii=False, indent=2))
            res   = a["result"][:500] + ("…" if len(a["result"]) > 500 else "")
            parts.append(f"""<div class="act">
  <div class="act-hdr">
    <span class="act-num">{i}</span>
    <span class="act-tool">{html.escape(a['tool'])}</span>
    <span class="act-time">{a['time']}</span>
  </div>
  <details><summary>Параметры</summary><pre class="code-block">{p_str}</pre></details>
  <div class="act-result">{html.escape(res)}</div>
</div>""")
        return "".join(parts)

    # ──────────────────────────────────────────────
    #  Zombies
    # ──────────────────────────────────────────────

    def _render_zombies(self) -> str:
        if not self.zombies:
            return ""
        rows = []
        for z in self.zombies:
            cls   = "killed" if z.get("killed") else "found"
            badge = "Удалён" if z.get("killed") else "Найден"
            rows.append(f"""<tr>
<td>{html.escape(z.get('kind',''))}</td>
<td style="font-family:monospace;font-size:.75rem">{html.escape(z.get('name',''))}</td>
<td><span class="ns-tag">{html.escape(z.get('namespace',''))}</span></td>
<td style="color:var(--muted)">{html.escape(z.get('reason',''))}</td>
<td>{html.escape(z.get('age','N/A'))}</td>
<td><span class="pill {cls}">{badge}</span></td>
</tr>""")
        return f"""<div class="sec">
  <div class="sec-title"><span class="ico">💀</span> Zombie-ресурсы ({len(self.zombies)})</div>
  <div class="tbl-wrap"><table>
    <thead><tr><th>Kind</th><th>Имя</th><th>Namespace</th><th>Причина</th><th>Возраст</th><th>Статус</th></tr></thead>
    <tbody>{"".join(rows)}</tbody>
  </table></div>
</div>"""

    # ──────────────────────────────────────────────
    #  Right-sizing
    # ──────────────────────────────────────────────

    def _render_rightsizing(self) -> tuple[str, str]:
        if not self.rightsizing:
            return "", ""

        rows = []
        labels, cpu_cur, cpu_rec, mem_cur, mem_rec = [], [], [], [], []

        for r in self.rightsizing:
            dep  = r.get("deployment", "")
            curr = r.get("current", {})
            rec  = r.get("recommended", {})
            act  = r.get("actual_avg", {})
            cs   = r.get("cpu_savings_pct", 0)
            ms   = r.get("mem_savings_pct", 0)
            rows.append(f"""<tr>
<td style="font-family:monospace;font-size:.75rem">{html.escape(dep)}</td>
<td>{html.escape(curr.get('cpu_request',''))}/{html.escape(curr.get('cpu_limit',''))}</td>
<td style="color:var(--muted)">{html.escape(act.get('cpu','N/A'))}</td>
<td style="color:var(--blue)">{html.escape(rec.get('cpu_request',''))}/{html.escape(rec.get('cpu_limit',''))}</td>
<td class="save-pct">{f'−{cs}%' if cs else '—'}</td>
<td>{html.escape(curr.get('memory_request',''))}/{html.escape(curr.get('memory_limit',''))}</td>
<td style="color:var(--muted)">{html.escape(act.get('memory','N/A'))}</td>
<td style="color:var(--blue)">{html.escape(rec.get('memory_request',''))}/{html.escape(rec.get('memory_limit',''))}</td>
<td class="save-pct">{f'−{ms}%' if ms else '—'}</td>
</tr>""")
            labels.append(dep)
            cpu_cur.append(self._parse_m(curr.get("cpu_limit","0m")))
            cpu_rec.append(self._parse_m(rec.get("cpu_limit","0m")))
            mem_cur.append(self._parse_mi(curr.get("memory_limit","0Mi")))
            mem_rec.append(self._parse_mi(rec.get("memory_limit","0Mi")))

        section = f"""<div class="sec">
  <div class="sec-title"><span class="ico">⚡</span> Right-Sizing ({len(self.rightsizing)} deployments)</div>
  <div class="g2" style="margin-bottom:1.25rem">
    <div class="chart-box"><canvas id="rsCpu"></canvas></div>
    <div class="chart-box"><canvas id="rsMem"></canvas></div>
  </div>
  <div class="tbl-wrap"><table>
    <thead>
      <tr>
        <th rowspan="2">Deployment</th>
        <th colspan="4" style="text-align:center;background:#060d18">CPU</th>
        <th colspan="4" style="text-align:center;background:#060d18">Memory</th>
      </tr>
      <tr>
        <th>Текущий</th><th>Реальный</th><th>Рекомендован</th><th>Экономия</th>
        <th>Текущий</th><th>Реальный</th><th>Рекомендован</th><th>Экономия</th>
      </tr>
    </thead>
    <tbody>{"".join(rows)}</tbody>
  </table></div>
</div>"""

        js = f"""<script>
const _rl={json.dumps(labels)};
const _bo=(t)=>{{return{{responsive:true,plugins:{{legend:{{labels:{{color:'#94a3b8',boxWidth:10}}}},title:{{display:true,text:t,color:'#60a5fa',font:{{size:13}}}}}},scales:{{x:{{ticks:{{color:'#94a3b8'}},grid:{{color:'#1e2d45'}}}},y:{{ticks:{{color:'#64748b'}},grid:{{color:'#1e2d45'}}}}}}}}}};
new Chart(document.getElementById('rsCpu'),{{type:'bar',data:{{labels:_rl,datasets:[
  {{label:'Текущий (m)',data:{json.dumps(cpu_cur)},backgroundColor:'rgba(248,113,113,.7)',borderRadius:4}},
  {{label:'Рекомендован (m)',data:{json.dumps(cpu_rec)},backgroundColor:'rgba(74,222,128,.7)',borderRadius:4}}
]}},options:_bo('CPU Limits (millicores)')}});
new Chart(document.getElementById('rsMem'),{{type:'bar',data:{{labels:_rl,datasets:[
  {{label:'Текущий (Mi)',data:{json.dumps(mem_cur)},backgroundColor:'rgba(248,113,113,.7)',borderRadius:4}},
  {{label:'Рекомендован (Mi)',data:{json.dumps(mem_rec)},backgroundColor:'rgba(74,222,128,.7)',borderRadius:4}}
]}},options:_bo('Memory Limits (MiB)')}});
</script>"""
        return section, js

    # ──────────────────────────────────────────────
    #  Helpers
    # ──────────────────────────────────────────────

    @staticmethod
    def _age(ts) -> str:
        if not ts:
            return "N/A"
        now = datetime.now(timezone.utc)
        cr  = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
        d   = now - cr
        dd, hh = d.days, d.seconds // 3600
        return f"{dd}d {hh}h" if dd else f"{hh}h"

    @staticmethod
    def _parse_m(v: str) -> int:
        try:
            return int(v.replace("m","")) if v and v != "N/A" else 0
        except Exception:
            return 0

    @staticmethod
    def _parse_mi(v: str) -> int:
        try:
            return int(v.replace("Mi","")) if v and v != "N/A" else 0
        except Exception:
            return 0
