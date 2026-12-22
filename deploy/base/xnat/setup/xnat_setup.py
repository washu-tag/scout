"""Apply the XNAT settings that only XNAT's REST API sets, as the Ansible xnat and
xnat_role_reconciler roles do after each deploy:

  1. the container service's Kubernetes backend, when the chart's containerService is on
     (roles/xnat/tasks/configure_cs.yaml);
  2. the site-wide anonymization script and switch (configure_site_anon.yaml);
  3. the DICOM SCP receivers (configure_dicom_scp.yaml);
  4. the role reconciler's own XNAT account, then a restart of the reconciler when the
     account was created or repaired (roles/xnat_role_reconciler/tasks/account.yaml).

The settings come from the XNAT release's values: ConfigMap xnat-defaults, then the
site's optional xnat-site-values (key values.yaml), merged as Helm merges them. Each step
changes only what differs, so a run with nothing to do sends no write.

Run once per spec change by the xnat-setup Job (base/xnat/setup). It signs in as admin at
most ADMIN_TRIES times per run, because XNAT locks an account after 20 refused sign-ins.
It never prints a password or a request body that carries one.
"""

from __future__ import annotations

import base64
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import yaml

SA = "/var/run/secrets/kubernetes.io/serviceaccount"
API = "https://kubernetes.default.svc"
ADMIN_TRIES, ADMIN_DELAY = 5, 180
READY_TRIES, READY_DELAY = 45, 20
RECONCILER = "xnat-role-reconciler"


class SetupError(Exception):
    """A step failed; the message never holds a secret."""


def log(msg: str) -> None:
    print("xnat-setup: " + msg, flush=True)


def to_bool(value) -> bool:
    """Ansible's bool filter."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    return str(value).strip().lower() in ("yes", "on", "1", "true", "y", "t")


def merge(base, over):
    """Helm's values merge: maps merge key by key, null deletes, anything else replaces."""
    if not (isinstance(base, dict) and isinstance(over, dict)):
        return over
    out = dict(base)
    for key, value in over.items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = merge(out.get(key), value)
    return out


# --- Plans: pure, tested against the role's templates ---------------------------------


def scp_plan(receivers: list, current: list) -> list:
    """Requests that make XNAT's receivers match `receivers` (templates/
    dicom-scp-plan.json.j2). A receiver is its AE title and port; unlisted ones stay."""
    plan = []
    for r in receivers:
        title, port = str(r["ae_title"]), int(r["port"])
        want = dict(r.get("settings") or {})
        want.update(aeTitle=title, port=port, enabled=to_bool(r.get("enabled", True)))
        have = next(
            (c for c in current if c.get("aeTitle") == title and c.get("port") == port),
            None,
        )
        label = "receiver {}:{}".format(title, port)
        if have is None:
            if want["enabled"]:
                plan.append(
                    dict(label=label, method="POST", path="/xapi/dicomscp", body=want)
                )
            continue
        diff = {k: v for k, v in want.items() if have.get(k) != v}
        if diff:
            path = "/xapi/dicomscp/{}".format(have["id"])
            plan.append(dict(label=label, method="PUT", path=path, body=diff))
    return plan


def anon_changes(want: dict, current: dict) -> dict:
    """The /xapi/anonymize/settings fields to change (templates/site-anon-changes.json.j2).
    An unset script or switch leaves XNAT's value alone."""
    changes = {}
    script = want.get("script") or ""
    if script and script != current.get("sitewideAnonymizationScript"):
        changes["sitewideAnonymizationScript"] = script
    if want.get("enabled") is not None:
        enabled = to_bool(want["enabled"])
        if enabled != to_bool(current.get("enableSitewideAnonymizationScript")):
            changes["enableSitewideAnonymizationScript"] = enabled
    return changes


def cs_config(release: str, settings: dict) -> dict:
    """The container service's Kubernetes DockerServer (templates/cs-config.json.j2)."""
    return {
        "name": "local",
        "backend": "kubernetes",
        "host": "",
        "cert-path": "",
        "path-translation-xnat-prefix": "",
        "path-translation-docker-prefix": "",
        "pull-images-on-xnat-init": False,
        "container-user": "",
        "auto-cleanup": False,
        "swarm-constraints": settings.get("swarmConstraints") or [],
        "kubernetes-tolerations": settings.get("kubernetesTolerations") or [],
        "max-concurrent-finalizing-jobs": "",
        "status-email-enabled": False,
        "gpu-vendor": "nvidia",
        "pvc_type": "split",
        "archive-pvc-name": release + "-archive",
        "build-pvc-name": release + "-build",
        "archive-path-translation": "",
        "build-path-translation": "",
        "combined-pvc-name": "",
        "combined-path-translation": "",
    }


def account_repairs(login: str, account, roles, signin_status: str) -> list:
    """The repairs the reconciler's account needs, by XNAT's answers (filter
    xnat_role_reconciler_needed_repairs). An answer that cannot be read keeps the
    request: sending it again is safe."""
    path = "/xapi/users/" + urllib.parse.quote(login, safe="")
    account = account if isinstance(account, dict) else {}
    repairs = []
    if not (account.get("enabled") is True and account.get("verified") is True):
        repairs.append(
            dict(
                label="enable and verify the reconciler account",
                method="PUT",
                path=path,
                body={"enabled": True, "verified": True},
                ok=(304,),
            )
        )
    if signin_status != "200":
        # Sent with the password as its body; the plan carries none.
        repairs.append(
            dict(
                label="set the reconciler account's password",
                method="PUT",
                path=path,
                secret=True,
            )
        )
    for role in ("Administrator", "non_expiring"):
        if not isinstance(roles, list) or role not in roles:
            repairs.append(
                dict(
                    label="grant {} to the reconciler account".format(role),
                    method="PUT",
                    path="{}/roles/{}".format(path, role),
                )
            )
    return repairs


def receiver_problems(receivers, service_receivers) -> list:
    """Receivers XNAT would listen on with no Service port to reach them."""
    if not isinstance(receivers, list):
        return ["scout.dicomScpReceivers must be a list"]
    problems, ports = [], {int(r["port"]) for r in service_receivers or []}
    for r in receivers:
        if not isinstance(r, dict) or "ae_title" not in r or "port" not in r:
            problems.append(
                "each scout.dicomScpReceivers entry needs ae_title and port"
            )
        elif to_bool(r.get("enabled", True)) and int(r["port"]) not in ports:
            problems.append(
                "receiver {}:{} has no port in dicom_scp.recievers, the Service's "
                "ports; add it there too".format(r["ae_title"], r["port"])
            )
    return problems


# --- I/O --------------------------------------------------------------------------------


def http(method, url, body=None, headers=None, context=None, timeout=30):
    """(status, text); status 0 when nothing answered."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError):
        return 0, ""


class Kube:
    def __init__(self, namespace: str):
        self.ns = namespace
        self.ctx = ssl.create_default_context(cafile=SA + "/ca.crt")

    def call(self, method, path, body=None, content_type="application/json"):
        with open(SA + "/token") as fh:
            token = fh.read().strip()
        headers = {"Authorization": "Bearer " + token}
        if body is not None:
            headers["Content-Type"] = content_type
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(
            API + path, data=data, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(req, timeout=30, context=self.ctx) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as err:
            return err.code, {}

    def values(self) -> dict:
        merged = {}
        for name, optional in (("xnat-defaults", False), ("xnat-site-values", True)):
            status, cm = self.call(
                "GET", "/api/v1/namespaces/{}/configmaps/{}".format(self.ns, name)
            )
            if status == 404 and optional:
                continue
            if status != 200:
                raise SetupError(
                    "cannot read ConfigMap {} (HTTP {})".format(name, status)
                )
            merged = merge(
                merged,
                yaml.safe_load(cm.get("data", {}).get("values.yaml") or "") or {},
            )
        return merged

    def restart(self, deployment: str) -> None:
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        patch = {
            "spec": {
                "template": {
                    "metadata": {
                        "annotations": {"kubectl.kubernetes.io/restartedAt": now}
                    }
                }
            }
        }
        path = "/apis/apps/v1/namespaces/{}/deployments/{}".format(self.ns, deployment)
        status, _ = self.call(
            "PATCH", path, patch, "application/strategic-merge-patch+json"
        )
        if status == 404:
            log("{} is not deployed yet: no restart needed".format(deployment))
        elif status != 200:
            raise SetupError("cannot restart {} (HTTP {})".format(deployment, status))
        else:
            log("restarted " + deployment)


class Xnat:
    def __init__(self, url: str, password: str):
        self.url = url.rstrip("/")
        self.auth = "Basic " + base64.b64encode(("admin:" + password).encode()).decode()

    def call(self, method, path, body=None, auth=None):
        return http(method, self.url + path, body, {"Authorization": auth or self.auth})

    def send(self, req: dict, secret_body: dict | None = None):
        """Send one planned request as admin; fail unless 2xx or an allowed status."""
        status, text = self.call(
            req["method"], req["path"], secret_body or req.get("body")
        )
        if 200 <= status < 300 or status in req.get("ok", ()):
            log("{}: HTTP {}".format(req["label"], status))
            return text
        detail = "" if req.get("secret") else ": " + " ".join(text.split())[:300]
        raise SetupError("{}: HTTP {}{}".format(req["label"], status, detail))

    def get_json(self, label, path, kind):
        status, text = self.call("GET", path)
        if status != 200:
            raise SetupError("{}: HTTP {}".format(label, status))
        try:
            body = json.loads(text)
        except ValueError:
            raise SetupError("{}: the answer is not JSON".format(label))
        if not isinstance(body, kind):
            raise SetupError("{}: unexpected answer".format(label))
        return body

    def wait(self) -> None:
        for _ in range(READY_TRIES):
            if (
                http("GET", self.url + "/xapi/siteConfig/buildInfo", timeout=10)[0]
                == 200
            ):
                break
            time.sleep(READY_DELAY)
        else:
            raise SetupError("XNAT's REST API did not answer in 15 minutes")
        # On a first boot XNAT answers before it creates admin; those refusals do not
        # count toward its lock. Few tries, far apart: each refusal of a wrong
        # password does.
        status = 0
        for attempt in range(ADMIN_TRIES):
            if attempt:
                time.sleep(ADMIN_DELAY)
            status = http(
                "GET",
                self.url + "/xapi/users/username",
                headers={"Authorization": self.auth},
                timeout=10,
            )[0]
            if status == 200:
                return
        raise SetupError(
            "XNAT did not accept admin with the xnat-admin Secret's password in {} tries "
            "(last HTTP status {}). 401 means admin does not exist yet or has another "
            "password in XNAT; set xnat_admin_password to admin's password, then bump "
            "xnat_setup_revision. XNAT locks an account after repeated refused "
            "sign-ins.".format(ADMIN_TRIES, status)
        )


# --- Steps ------------------------------------------------------------------------------


def container_service(xnat: Xnat, values: dict, release: str) -> None:
    if not to_bool(values.get("containerService", False)):
        return
    status, text = xnat.call("GET", "/xapi/docker/server")
    if status != 200:
        raise SetupError("read the container service backend: HTTP {}".format(status))
    if "kubernetes" in text:
        return
    settings = (values.get("scout") or {}).get("containerService") or {}
    xnat.send(
        dict(
            label="register the container service's Kubernetes backend",
            method="POST",
            path="/xapi/docker/server",
            body=cs_config(release, settings),
        )
    )


def site_anonymization(xnat: Xnat, want: dict) -> None:
    if not (want.get("script") or want.get("enabled") is not None):
        return
    current = xnat.get_json(
        "read the site anonymization settings", "/xapi/anonymize/settings", dict
    )
    changes = anon_changes(want, current)
    if changes:
        xnat.send(
            dict(
                label="site anonymization settings",
                method="POST",
                path="/xapi/anonymize/settings",
                body=changes,
            )
        )


def dicom_scp(xnat: Xnat, receivers: list) -> None:
    current = xnat.get_json("read the DICOM SCP receivers", "/xapi/dicomscp", list)
    for req in scp_plan(receivers, current):
        xnat.send(req)


def reconciler_account(
    xnat: Xnat, kube: Kube, login: str, password: str, host: str
) -> None:
    if login == "admin":
        raise SetupError("the reconciler's XNAT login must not be admin")
    logins = xnat.get_json("list logins", "/xapi/users", list)
    if not logins:
        # XNAT answers [] when its query fails; the list always holds admin.
        raise SetupError(
            "XNAT answered its list of logins with an empty list; no change made"
        )
    path = "/xapi/users/" + urllib.parse.quote(login, safe="")
    exists, signin = login in logins, ""
    if exists:
        rows = xnat.get_json(
            "read the reconciler account's auth links",
            "/xapi/users/authDetails/{}/".format(urllib.parse.quote(login, safe="")),
            list,
        )
        if any(row.get("authMethod") != "localdb" for row in rows):
            raise SetupError(
                "the XNAT account {} is linked to an SSO identity, so it belongs to that "
                "identity's user and must not become the reconciler's account".format(
                    login
                )
            )
        # One sign-in with the reconciler's credentials: a refusal means its password
        # changed, so the reconciler sits in its credentials stop until restarted.
        own = "Basic " + base64.b64encode((login + ":" + password).encode()).decode()
        signin = str(
            http(
                "GET",
                xnat.url + "/xapi/users/username",
                headers={"Authorization": own},
                timeout=10,
            )[0]
        )
    else:
        xnat.send(
            dict(
                label="create the reconciler's XNAT account",
                method="POST",
                path="/xapi/users",
                secret=True,
            ),
            secret_body={
                "username": login,
                "password": password,
                "email": "{}@{}".format(login, host),
                "firstName": "XNAT role",
                "lastName": "reconciler",
                "enabled": True,
                "verified": True,
            },
        )
    status, text = xnat.call("GET", path)
    account = json.loads(text) if status == 200 and text.startswith("{") else None
    status, text = xnat.call("GET", path + "/roles")
    roles = json.loads(text) if status == 200 and text.startswith("[") else None
    repairs = account_repairs(login, account, roles, signin)
    for req in repairs:
        if req.get("secret"):
            xnat.send(req, secret_body={"password": password})
        else:
            xnat.send(req)
    if not exists or repairs:
        kube.restart(RECONCILER)
    else:
        log("the reconciler's XNAT account needs no change")


def read_secret(path: str) -> str:
    with open(path) as fh:
        value = fh.read().strip()
    if not value:
        raise SetupError("{} is empty".format(path))
    return value


def main() -> int:
    try:
        kube = Kube(os.environ["NAMESPACE"])
        values = kube.values()
        scout = values.get("scout") or {}
        receivers = scout.get("dicomScpReceivers") or []
        problems = receiver_problems(
            receivers, (values.get("dicom_scp") or {}).get("recievers")
        )
        if problems:
            raise SetupError("; ".join(problems))
        xnat = Xnat(
            os.environ["XNAT_URL"], read_secret(os.environ["ADMIN_PASSWORD_FILE"])
        )
        xnat.wait()
        container_service(xnat, values, os.environ["XNAT_RELEASE"])
        site_anonymization(xnat, scout.get("siteAnonymization") or {})
        dicom_scp(xnat, receivers)
        reconciler_account(
            xnat,
            kube,
            os.environ["RECONCILER_LOGIN"],
            read_secret(os.environ["RECONCILER_PASSWORD_FILE"]),
            os.environ["SERVER_HOSTNAME"],
        )
    except SetupError as err:
        log("failed: {}".format(err))
        return 1
    log("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
