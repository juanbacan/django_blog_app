import base64
import unittest
from unittest.mock import patch

from update_package_consumers import BOT, update_project


SOURCE = "owner/example-package"
BRANCH = "dependencias/example-package/main"
COMMIT_PREFIX = "Actualizar example-package a "
REPOSITORY = "/repos/owner/project"
ROW = {"repo": "owner/project", "manifest": "requirements.txt", "create": False}
CONFIG = {"distribution": "example-package"}
BEFORE = "a" * 40
AFTER = "b" * 40
BASE = "c" * 40
OLD_BASE = "d" * 40
HEAD = "e" * 40


def manifest(sha):
    return {"content": base64.b64encode(
        f"example-package @ git+https://github.com/{SOURCE}.git@{sha}\n".encode()
    ).decode()}


class UpdateProjectTests(unittest.TestCase):
    def setUp(self):
        self.responses = {
            ("GET", f"{REPOSITORY}/git/ref/heads/main"): {"object": {"sha": BASE}},
            ("GET", f"{REPOSITORY}/contents/requirements.txt?ref={BASE}"): manifest(BEFORE),
            ("GET", f"/repos/{SOURCE}/compare/{BEFORE}...{AFTER}?per_page=1"): {"status": "ahead"},
            ("GET", f"{REPOSITORY}/pulls?base=main&head=owner%3Adependencias%2Fexample-package%2Fmain&state=open"): [],
            ("GET", f"{REPOSITORY}/git/ref/heads/{BRANCH}"): None,
            ("GET", f"{REPOSITORY}/git/commits/{BASE}"): {"tree": {"sha": "base-tree"}},
            ("POST", f"{REPOSITORY}/git/trees"): {"sha": "new-tree"},
            ("POST", f"{REPOSITORY}/git/commits"): {"sha": "new-head"},
            ("POST", f"{REPOSITORY}/git/refs"): {},
            ("PATCH", f"{REPOSITORY}/git/refs/heads/{BRANCH}"): {},
            ("POST", f"{REPOSITORY}/pulls"): {},
        }
        self.writes = {}

    def request(self, token, method, url, data=None, missing=False):
        if method != "GET":
            self.assertNotIn((method, url), self.writes)
            self.writes[method, url] = data
        return self.responses[method, url]

    def run_update(self):
        with patch("update_package_consumers.request", side_effect=self.request):
            return update_project("source", "app", SOURCE, AFTER, CONFIG, ROW, dry_run=False)

    def existing_pr(self, sha, base, filenames=("requirements.txt",)):
        query = "pulls?base=main&head=owner%3Adependencias%2Fexample-package%2Fmain&state=open"
        self.responses["GET", f"{REPOSITORY}/{query}"] = [{"user": {"login": BOT}}]
        self.responses["GET", f"{REPOSITORY}/git/ref/heads/{BRANCH}"] = {"object": {"sha": HEAD}}
        self.responses["GET", f"{REPOSITORY}/git/commits/{HEAD}"] = {
            "message": COMMIT_PREFIX + sha, "parents": [{"sha": base}],
        }
        self.responses["GET", f"{REPOSITORY}/compare/{base}...{HEAD}?per_page=1"] = {
            "files": [{"filename": filename} for filename in filenames],
        }
        self.responses["GET", f"{REPOSITORY}/contents/requirements.txt?ref={HEAD}"] = manifest(sha)

    def test_first_push_opens_pr_for_fixed_branch(self):
        self.assertEqual(self.run_update(), "PR abierto")
        self.assertEqual(self.writes["POST", f"{REPOSITORY}/pulls"]["head"], BRANCH)
        self.assertEqual(self.writes["POST", f"{REPOSITORY}/pulls"]["base"], "main")

    def test_new_push_updates_existing_pr_using_current_project_main(self):
        self.existing_pr(BEFORE, OLD_BASE)
        self.assertEqual(self.run_update(), "PR actualizado")
        self.assertNotIn(("POST", f"{REPOSITORY}/pulls"), self.writes)
        self.assertEqual(self.writes["POST", f"{REPOSITORY}/git/trees"]["base_tree"], "base-tree")
        self.assertEqual(self.writes["POST", f"{REPOSITORY}/git/commits"]["parents"], [BASE, HEAD])
        self.assertEqual(self.writes["PATCH", f"{REPOSITORY}/git/refs/heads/{BRANCH}"], {
            "sha": "new-head", "force": False,
        })

    def test_same_push_is_idempotent(self):
        self.existing_pr(AFTER, BASE)
        self.assertEqual(self.run_update(), "PR ya actualizado")
        self.assertFalse(self.writes)

    def test_unrelated_branch_changes_are_preserved(self):
        self.existing_pr(BEFORE, OLD_BASE, ("requirements.txt", "README.md"))
        with self.assertRaisesRegex(ValueError, "fuera del manifiesto"):
            self.run_update()
        self.assertFalse(self.writes)
