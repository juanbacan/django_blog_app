"""Keep one Django package update PR per active consumer at the tip of main."""
import base64
import json
import os
import re
import subprocess
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen


API = "https://api.github.com"
SHA = re.compile(r"^[0-9a-f]{40}$")
MANIFEST = re.compile(r"^(requirements[\w.-]*\.txt|requirements/paquete-[\w-]+\.txt)$")
REPO = re.compile(r"^[\w.-]+/[\w.-]+$")
BOT = "pr-de-paquetes-django-juanbacan[bot]"


class ApiError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__(f"GitHub devolvió HTTP {status}")


def request(token, method, path, data=None, missing=False):
    payload = None if data is None else json.dumps(data).encode()
    req = Request(
        API + path,
        method=method,
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    for attempt in range(3):
        try:
            with urlopen(req, timeout=25) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code == 404 and missing:
                return None
            if error.code not in (502, 503, 504) or method != "GET" or attempt == 2:
                raise ApiError(error.code) from None
            time.sleep(2 ** attempt)


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def app_token(owner, repo_names):
    private_key = os.environ.get("PACKAGE_PR_APP_KEY")
    client_id = os.environ.get("PACKAGE_PR_APP_CLIENT_ID")
    if not private_key or not client_id:
        raise ValueError("Falta configurar la GitHub App para abrir PR de paquetes.")
    now = int(time.time())
    unsigned = b".".join((
        b64url(b'{"alg":"RS256","typ":"JWT"}'),
        b64url(json.dumps({"iat": now - 60, "exp": now + 480, "iss": client_id}).encode()),
    ))
    with tempfile.NamedTemporaryFile() as key:
        key.write(private_key.encode())
        key.flush()
        signed = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", key.name],
            input=unsigned, capture_output=True, check=True,
        ).stdout
    jwt = (unsigned + b"." + b64url(signed)).decode()
    installations = request(jwt, "GET", "/app/installations?per_page=100")
    installation = next(i for i in installations if i["account"]["login"].lower() == owner.lower())
    access = request(jwt, "POST", f"/app/installations/{installation['id']}/access_tokens", {
        "repositories": repo_names,
        "permissions": {"contents": "write", "pull_requests": "write"},
    })
    return access["token"]


def main_commit(token, source, module):
    path = f"/repos/{source}/git"
    target = request(token, "GET", f"{path}/ref/heads/main")["object"]
    sha = target["sha"]
    if target["type"] != "commit" or not SHA.fullmatch(sha):
        raise ValueError("La rama main del paquete no apunta a un commit válido.")
    commit = request(token, "GET", f"{path}/commits/{sha}")
    tree = request(token, "GET", f"{path}/trees/{commit['tree']['sha']}?recursive=1")
    migration = re.compile(rf"^{re.escape(module)}/migrations/[0-9][^/]*\.py$")
    if not any(migration.fullmatch(row["path"]) for row in tree["tree"]):
        raise ValueError("El commit del paquete debe incluir sus migraciones de Django.")
    return sha


def manifest_update(original, distribution, source, target, allow_create):
    pattern = re.compile(
        rf"^(?P<before>[ \t]*{re.escape(distribution)}[ \t]*@[ \t]*"
        rf"git\+https://github\.com/{re.escape(source)}(?:\.git)?@)"
        rf"(?P<ref>[^\s;#]+)(?P<after>[^\r\n]*)\r?$",
        re.IGNORECASE | re.MULTILINE,
    )
    matches = list(pattern.finditer(original))
    if len(matches) > 1:
        raise ValueError("La dependencia aparece más de una vez en el manifiesto.")
    if matches:
        match = matches[0]
        return match["ref"], original[:match.start("ref")] + target + original[match.end("ref"):]
    if original or not allow_create:
        raise ValueError("La referencia del paquete ya no coincide con el manifiesto configurado.")
    return None, f"{distribution} @ git+https://github.com/{source}.git@{target}\n"


def update_project(source_token, token, source, sha, config, row, dry_run):
    repository = row["repo"]
    manifest = row["manifest"]
    distribution = config["distribution"]
    branch = f"dependencias/{source.split('/')[-1]}/main"
    commit_prefix = f"Actualizar {distribution} a "
    api = f"/repos/{repository}"
    base = request(token, "GET", f"{api}/git/ref/heads/main")["object"]["sha"]
    contents_path = f"{api}/contents/{quote(manifest, safe='/')}"
    file = request(token, "GET", f"{contents_path}?ref={base}", missing=True)
    original = base64.b64decode(file["content"]).decode() if file else ""
    previous, content = manifest_update(original, distribution, source, sha, row["create"] and not file)
    previous = previous or row.get("baseline")
    if previous == sha:
        return "ya actualizado"
    if previous:
        relative = request(
            source_token, "GET", f"/repos/{source}/compare/{quote(previous, safe='')}...{sha}?per_page=1",
        )["status"]
        if relative in ("identical", "behind"):
            return "sin versión posterior"
        if relative != "ahead":
            raise ValueError("El historial del paquete en main diverge de la versión fijada.")
    owner = repository.split("/")[0]
    query = f"{api}/pulls?base=main&head={quote(f'{owner}:{branch}', safe='')}"
    open_prs = request(token, "GET", f"{query}&state=open")
    if open_prs and (len(open_prs) != 1 or open_prs[0]["user"]["login"] != BOT):
        raise ValueError("La rama de actualización ya se usa en otro PR.")

    message = commit_prefix + sha
    branch_ref = request(token, "GET", f"{api}/git/ref/heads/{branch}", missing=True)
    head = None
    unchanged = False
    if branch_ref:
        head = branch_ref["object"]["sha"]
        current = request(token, "GET", f"{api}/git/commits/{head}")
        previous_sha = current["message"].removeprefix(commit_prefix)
        if not SHA.fullmatch(previous_sha) or not current["parents"]:
            raise ValueError("La rama de actualización contiene cambios ajenos a la App.")
        previous_base = current["parents"][0]["sha"]
        changes = request(token, "GET", f"{api}/compare/{previous_base}...{head}?per_page=1")
        if {file["filename"] for file in changes["files"]} != {manifest}:
            raise ValueError("La rama de actualización cambia archivos fuera del manifiesto.")
        if previous_sha == sha and previous_base == base:
            remote = request(token, "GET", f"{contents_path}?ref={head}")
            unchanged = base64.b64decode(remote["content"]).decode() == content
    if unchanged:
        if open_prs:
            return "PR ya actualizado"
        latest = request(token, "GET", f"{query}&state=all&per_page=1")
        if latest and latest[0]["head"]["sha"] == head:
            return "PR ya cerrado"
    if dry_run:
        return "actualización prevista" if open_prs else "PR previsto"

    if not unchanged:
        parent = request(token, "GET", f"{api}/git/commits/{base}")
        tree = request(token, "POST", f"{api}/git/trees", {
            "base_tree": parent["tree"]["sha"],
            "tree": [{"path": manifest, "mode": "100644", "type": "blob", "content": content}],
        })
        # Keep the bot branch history and include the latest project main in the PR.
        parents = [base, head] if head and head != base else [base]
        commit = request(token, "POST", f"{api}/git/commits", {
            "message": message,
            "tree": tree["sha"],
            "parents": parents,
        })
        if head:
            request(token, "PATCH", f"{api}/git/refs/heads/{branch}", {
                "sha": commit["sha"], "force": False,
            })
        else:
            request(token, "POST", f"{api}/git/refs", {
                "ref": f"refs/heads/{branch}", "sha": commit["sha"],
            })
    if open_prs:
        return "PR actualizado"

    body = (
        f"Fija `{distribution}` al commit de `main` indicado en `{manifest}`. "
        "La App actualiza este PR con los siguientes pushes a `main` del paquete.\n\n"
        "Al fusionar este PR en `main`, el despliegue existente instalará esta versión "
        "y ejecutará las migraciones de Django."
    )
    try:
        request(token, "POST", f"{api}/pulls", {
            "head": branch, "base": "main",
            "title": f"Actualizar {distribution} desde main", "body": body,
        })
    except ApiError as error:
        if error.status == 422 and request(token, "GET", f"{query}&state=open"):
            return "PR ya registrado"
        raise
    return "PR abierto"


def main():
    source = os.environ["GITHUB_REPOSITORY"]
    source_token = os.environ["PACKAGE_SOURCE_TOKEN"]
    dry_run = os.environ["GITHUB_EVENT_NAME"] == "workflow_dispatch"
    raw = os.environ.get("PACKAGE_PR_CONSUMERS")
    if not raw:
        raise ValueError("Falta el mapa cifrado de consumidores de este paquete.")
    config = json.loads(raw)
    owner = source.split("/")[0]
    rows = config["consumers"]
    if config["source"].lower() != source.lower() or not all(
        REPO.fullmatch(row["repo"]) and row["repo"].split("/")[0].lower() == owner.lower()
        and MANIFEST.fullmatch(row["manifest"]) for row in rows
    ):
        raise ValueError("El mapa de consumidores no corresponde a este paquete.")
    sha = main_commit(source_token, source, config["module"])
    if not rows:
        print("Esta versión no tiene consumidores activos.")
        return 0
    names = sorted({row["repo"].split("/")[-1] for row in rows})
    if len(names) != len(rows):
        raise ValueError("El mapa contiene consumidores duplicados.")
    token = app_token(owner, names)
    counts = {}
    errors = 0
    for index, row in enumerate(rows, start=1):
        try:
            result = update_project(source_token, token, source, sha, config, row, dry_run)
            counts[result] = counts.get(result, 0) + 1
        except ApiError as error:
            errors += 1
            print(f"Consumidor {index}: {error}.")
        except ValueError as error:
            errors += 1
            print(f"Consumidor {index}: {error}.")
    print(f"{len(rows)} consumidores, {errors} errores. " +
          ", ".join(f"{label}: {amount}" for label, amount in sorted(counts.items())))
    return bool(errors)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ApiError, ValueError) as error:
        raise SystemExit(str(error)) from None
    except (KeyError, StopIteration, OSError, subprocess.CalledProcessError):
        raise SystemExit("Faltan credenciales válidas o permisos para consultar los repositorios.") from None
