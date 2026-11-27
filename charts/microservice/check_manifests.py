"""Assert the properties the chart promises, on `helm template` output (stdin).

    helm template ... | python3 check_manifests.py <service>
"""

import re
import sys

import yaml

EXPECTED_SECRET_ENV = {
    "orders": ("orders-svc-secrets", {"DATABASE_URL", "REDIS_URL"}),
    "payments": ("payments-svc-secrets", {"DATABASE_URL"}),
    "notify": ("notify-svc-secrets", {"REDIS_URL"}),
}
CREDENTIAL_URL = re.compile(r"://[^/\s:@]*:[^/\s@]+@")  # scheme://user:pass@host

svc = sys.argv[1]
docs = [d for d in yaml.safe_load_all(sys.stdin) if d]
HOOK = "helm.sh/hook"
hooks = [d for d in docs if HOOK in (d["metadata"].get("annotations") or {})]
by_kind = {d["kind"]: d for d in docs if d not in hooks}
errors: list[str] = []


def check(cond: bool, msg: str) -> None:
    if not cond:
        errors.append(msg)


for kind in ("Deployment", "Service", "ServiceAccount", "PodDisruptionBudget", "ConfigMap"):
    check(kind in by_kind, f"missing {kind}")
if errors:
    sys.exit("\n".join(f"    - {e}" for e in errors))

dep = by_kind["Deployment"]
pod = dep["spec"]["template"]
pod_labels = pod["metadata"]["labels"]
spec = pod["spec"]
containers = spec["containers"]
all_containers = containers + spec.get("initContainers", [])
app = containers[0]


def selects_pods(selector: dict, what: str) -> None:
    check(bool(selector) and all(pod_labels.get(k) == v for k, v in selector.items()), f"{what} selector doesn't match pod labels")


# Probes
check(app["livenessProbe"]["httpGet"]["path"] == "/healthz", "liveness probe is not /healthz")
check(app["readinessProbe"]["httpGet"]["path"] == "/readyz", "readiness probe is not /readyz")
check(any(p["name"] == "http" for p in app["ports"]), "no named http port")

# Resources on every container (init too)
for c in all_containers:
    for section in ("requests", "limits"):
        for res in ("cpu", "memory"):
            check(res in c.get("resources", {}).get(section, {}), f"{c['name']}: no {section}.{res}")

# Non-root, locked-down security context
psc = spec["securityContext"]
check(psc.get("runAsNonRoot") is True and psc.get("runAsUser", 0) > 0, "pod not forced non-root")
check(psc.get("seccompProfile", {}).get("type") == "RuntimeDefault", "no RuntimeDefault seccomp")
for c in all_containers:
    sc = c.get("securityContext", {})
    check(sc.get("allowPrivilegeEscalation") is False, f"{c['name']}: privilege escalation allowed")
    check(sc.get("readOnlyRootFilesystem") is True, f"{c['name']}: root filesystem writable")
    check("ALL" in sc.get("capabilities", {}).get("drop", []), f"{c['name']}: capabilities not dropped")
check(spec.get("automountServiceAccountToken") is False, "service account token mounted")
check(spec.get("serviceAccountName") == by_kind["ServiceAccount"]["metadata"]["name"], "pod doesn't use the chart's ServiceAccount")

# Topology spread across zones, selecting this app's pods
tsc = spec.get("topologySpreadConstraints", [])
zone = [t for t in tsc if t["topologyKey"] == "topology.kubernetes.io/zone"]
check(bool(zone), "no zone topologySpreadConstraint")
for t in tsc:
    selects_pods(t.get("labelSelector", {}).get("matchLabels", {}), f"topologySpread {t['topologyKey']}")

# HA: >= 2 replicas, zero-downtime rollout, PDB covering the pods
check(dep["spec"]["replicas"] >= 2, "fewer than 2 replicas")
check(dep["spec"]["strategy"]["rollingUpdate"]["maxUnavailable"] == 0, "rollout may drop capacity")
pdb = by_kind["PodDisruptionBudget"]["spec"]
check(("minAvailable" in pdb) != ("maxUnavailable" in pdb), "PDB must set exactly one of minAvailable/maxUnavailable")
selects_pods(pdb["selector"]["matchLabels"], "PodDisruptionBudget")

# Service routes to the pods' http port
svc_spec = by_kind["Service"]["spec"]
selects_pods(svc_spec["selector"], "Service")
check(svc_spec["ports"][0]["targetPort"] == "http", "Service targetPort is not the http port")

# Config via ConfigMap (envFrom), secrets only via secretKeyRef
cm = by_kind["ConfigMap"]
check(any(e.get("configMapRef", {}).get("name") == cm["metadata"]["name"] for e in app.get("envFrom", [])), "ConfigMap not loaded with envFrom")
secret_name, secret_vars = EXPECTED_SECRET_ENV[svc]
refs = {e["name"]: e["valueFrom"]["secretKeyRef"]["name"] for e in app.get("env", []) if "valueFrom" in e}
check(set(refs) == secret_vars, f"secret env vars {sorted(refs)} != {sorted(secret_vars)}")
check(set(refs.values()) == {secret_name}, f"secret refs point at {set(refs.values())}, expected {secret_name}")
for key, value in cm["data"].items():
    check(key not in secret_vars, f"secret var {key} is in the ConfigMap")
    check(not CREDENTIAL_URL.search(value), f"ConfigMap {key} contains a URL with credentials")
check(not any("value" in e and e["name"] in secret_vars for e in app.get("env", [])), "secret var set as a literal value")

# Migrations: orders runs Alembic in an init container with the same env
if svc == "orders":
    init = {c["name"]: c for c in spec.get("initContainers", [])}
    check("migrate" in init and init["migrate"]["command"] == ["alembic", "upgrade", "head"], "no alembic init container")
    if "migrate" in init:
        check(init["migrate"].get("env") == app.get("env"), "init container env differs from the app's")
else:
    check(not spec.get("initContainers"), f"{svc} should have no init containers")

# Database bootstrap hook (payments only): Job + its own SA, both hooks that
# run before install/upgrade, SA first; same lockdown as the app; no literals
# for secret vars; config inline (the ConfigMap doesn't exist yet).
if svc == "payments":
    job = next((d for d in hooks if d["kind"] == "Job"), None)
    hook_sa = next((d for d in hooks if d["kind"] == "ServiceAccount"), None)
    check(job is not None and hook_sa is not None, "payments: missing db-bootstrap Job or its ServiceAccount hook")
    if job and hook_sa:
        ja, sa_a = job["metadata"]["annotations"], hook_sa["metadata"]["annotations"]
        check(ja[HOOK] == "pre-install,pre-upgrade" == sa_a[HOOK], "bootstrap hooks must be pre-install,pre-upgrade")
        check(int(sa_a["helm.sh/hook-weight"]) < int(ja["helm.sh/hook-weight"]), "bootstrap SA must be created before the Job")
        check("before-hook-creation" in ja["helm.sh/hook-delete-policy"], "bootstrap Job not replaced on re-run")
        jspec = job["spec"]["template"]["spec"]
        jc = jspec["containers"][0]
        check(jspec["serviceAccountName"] == hook_sa["metadata"]["name"] == "payments-svc-db-bootstrap", "bootstrap Job SA name")
        check(jspec["restartPolicy"] == "Never" and jspec.get("automountServiceAccountToken") is False, "bootstrap pod spec")
        check(jc["command"] == ["python", "-m", "app.bootstrap_db"], "bootstrap command")
        check(jspec["securityContext"] == psc and jc["securityContext"] == app["securityContext"], "bootstrap security context differs from the app's")
        check(jc["resources"] == app["resources"], "bootstrap resources differ from the app's")
        jenv = {e["name"]: e for e in jc["env"]}
        check(not jc.get("envFrom"), "bootstrap Job must not depend on the release ConfigMap")
        for key, value in cm["data"].items():
            check(jenv.get(key, {}).get("value") == value, f"bootstrap Job missing inline config {key}")
        for var in ("DATABASE_URL", "BOOTSTRAP_ADMIN_URL"):
            check("secretKeyRef" in jenv.get(var, {}).get("valueFrom", {}), f"bootstrap {var} must come from a secretKeyRef")
else:
    check(not hooks, f"{svc} should have no hooks")

if errors:
    sys.exit("\n".join(f"    - {e}" for e in errors))
