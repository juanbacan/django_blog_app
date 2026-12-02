"""Open one dependency PR per published package release and active consumer."""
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
TAG = re.compile(r"^v?[0-9]+\.[0-9]+\.[0-9]+(?:[.-][a-zA-Z0-9]+)*$")
MANIFEST = re.compile(r"^(requirements[\w.-]*\.txt|requirements/paquete-[\w-]+\.txt)$")
REPO = re.compile(r"^[\w.-]+/[\w.-]+$")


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


def release_commit(token, source, tag, module, dry_run=False):
    path = f"/repos/{source}/git"
    if dry_run and SHA.fullmatch(tag):
        target = {"type": "commit", "sha": request(token, "GET", f"{path}/commits/{tag}")["sha"]}
    elif TAG.fullmatch(tag):
        target = request(token, "GET", f"{path}/ref/tags/{quote(tag, safe='')}")["object"]
    else:
        raise ValueError("La release necesita una etiqueta versionada como v1.2.3.")
    for _ in range(5):
        if target["type"] != "tag":
            break
        target = request(token, "GET", f"{path}/tags/{target['sha']}")["object"]
    sha = target["sha"]
    if target["type"] != "commit" or not SHA.fullmatch(sha):
        raise ValueError("La etiqueta no apunta a un commit válido.")
    tree = request(token, "GET", f"{path}/trees/{sha}?recursive=1")
    migration = re.compile(rf"^{re.escape(module)}/migrations/[0-9][^/]*\.py$")
    if not any(migration.fullmatch(row["path"]) for row in tree["tree"]):
        raise ValueError("La versión publicada debe incluir las migraciones del paquete.")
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


def update_project(source_token, token, source, sha, tag, config, row, dry_run):
    repository = row["repo"]
    manifest = row["manifest"]
    api = f"/repos/{repository}"
    branch_path = f"{api}/git/refs/heads"
    base = request(token, "GET", f"{api}/git/ref/heads/main")["object"]["sha"]
    file = request(token, "GET", f"{api}/contents/{quote(manifest, safe='/')}?ref={base}", missing=True)
    original = base64.b64decode(file["content"]).decode() if file else ""
    previous, content = manifest_update(original, config["distribution"], source, sha, row["create"] and not file)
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
            raise ValueError("El historial de la release diverge de la versión fijada.")
    package = source.split("/")[-1]
    branch = f"dependencias/{package}/{tag}-{sha[:8]}"
    owner = repository.split("/")[0]
    query = f"{api}/pulls?base=main&head={quote(f'{owner}:{branch}', safe='')}&state=all"
    previous_prs = request(token, "GET", query)
    if previous_prs:
        return "PR ya registrado"
    if dry_run:
        return "PR previsto"

    branch_ref = request(token, "GET", f"{api}/git/ref/heads/{branch}", missing=True)
    if branch_ref:
        head = branch_ref["object"]["sha"]
        remote = request(token, "GET", f"{api}/contents/{quote(manifest, safe='/')}?ref={head}")
        if base64.b64decode(remote["content"]).decode() != content:
            raise ValueError("La rama del PR ya existe con cambios distintos.")
    else:
        parent = request(token, "GET", f"{api}/git/commits/{base}")
        tree = request(token, "POST", f"{api}/git/trees", {
            "base_tree": parent["tree"]["sha"],
            "tree": [{"path": manifest, "mode": "100644", "type": "blob", "content": content}],
        })
        commit = request(token, "POST", f"{api}/git/commits", {
            "message": f"Actualizar {config['distribution']} a {tag}",
            "tree": tree["sha"],
            "parents": [base],
        })
        try:
            request(token, "POST", f"{api}/git/refs", {
                "ref": f"refs/heads/{branch}", "sha": commit["sha"],
            })
        except ApiError as error:
            if error.status == 422 and request(token, "GET", query):
                return "PR ya registrado"
            raise
    body = (
        f"Actualiza `{config['distribution']}` a [{tag}](https://github.com/{source}/releases/tag/{tag}).\n\n"
        f"Commit del paquete: `{sha}`.\n\n"
        "Al fusionar este PR en `main`, el despliegue existente instalará esta versión "
        "y ejecutará las migraciones de Django."
    )
    try:
        request(token, "POST", f"{api}/pulls", {
            "head": branch, "base": "main",
            "title": f"Actualizar {config['distribution']} a {tag}", "body": body,
        })
    except ApiError as error:
        if error.status == 422 and request(token, "GET", query):
            return "PR ya registrado"
        raise
    return "PR abierto"


def main():
    source = os.environ["GITHUB_REPOSITORY"]
    tag = os.environ["PACKAGE_TAG"]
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
    sha = release_commit(source_token, source, tag, config["module"], dry_run)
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
            result = update_project(source_token, token, source, sha, tag, config, row, dry_run)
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
