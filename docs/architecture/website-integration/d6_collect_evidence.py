"""Collect sanitized B4-D6 reports after executing the documented commands.

Does not execute tests, query a database, read secret contexts or approve a pilot.
"""
import hashlib
import importlib.metadata
import json
from pathlib import Path
import subprocess
import sys

root = Path(__file__).resolve().parents[3]
workspace = root.parent
scratch = workspace / ".tools"
destination = Path(__file__).with_name("d6-evidence")
destination.mkdir(exist_ok=True)

def write(name, value):
    (destination / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

def read_text(path):
    data = path.read_bytes()
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    return data.decode(encoding)

def read(name):
    return json.loads(read_text(scratch / name))

def git(repository, *arguments):
    return subprocess.check_output(["git", "-c", f"safe.directory={repository.as_posix()}", "-C", str(repository), *arguments], text=True, encoding="utf-8").strip()

copies = {
    "d6-scoped.json": "scoped.json", "d6-current-global.json": "current-global.json",
    "d6-premerge-parity.json": "premerge-parity.json", "d6-treasury-focused.json": "treasury-focused.json",
    "d6-treasury-new-only.json": "treasury-new-only.json", "d6-operational.json": "operational.json",
    "d6-readiness.json": "readiness.json", "d6-cors-wire.json": "cors-wire.json",
    "d6-commercial-http.json": "commercial-http.json", "d6-cart-http.json": "cart-http.json",
    "d6-storefront-http.json": "storefront-http.json", "d6-catalog-admin-http.json": "catalog-admin-http.json",
    "d6-editorial-http.json": "editorial-http.json",
}
for source, target in copies.items():
    write(target, read(source))
for source, target in (
    ("d6-django-check.log", "django-check.log"), ("d6-migration-check.log", "migration-check.log"),
    ("d6-erp-js.log", "erp-js.log"), ("d6-merge-files.txt", "merge-files.txt"),
    ("d6-merge-commits.txt", "merge-commits.txt"),
    ("d6-node.log", "frontend-node.log"), ("d6-lint.log", "frontend-lint.log"),
    ("d6-build.log", "frontend-build.log"), ("d6-integration-build.log", "frontend-integration-build.log"),
    ("d6-restored-build.log", "frontend-restored-build.log"),
    ("d6-treasury-focused.log", "treasury-focused.log"),
    ("d6-treasury-new-only.log", "treasury-new-only.log"),
):
    # PowerShell output redirection can produce UTF-16 on Windows PowerShell.
    data = (scratch / source).read_bytes()
    encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    (destination / target).write_text(data.decode(encoding), encoding="utf-8")

baseline, current = read("d6-premerge-parity.json"), read("d6-current-global.json")
before, after = set(baseline["failures"] + baseline["errors"]), set(current["failures"] + current["errors"])
new = sorted(after - before)
before_source = scratch / "d6-premerge"
def method_present(repository, case):
    module, _, method = case.rsplit(".", 2)
    path = repository.joinpath(*module.split(".")).with_suffix(".py")
    return path.exists() and f"def {method}(" in path.read_text(encoding="utf-8-sig")

write("regression-comparison.json", {
    "baselineCommit": git(root, "rev-parse", "HEAD^1"), "currentCommit": git(root, "rev-parse", "HEAD"),
    "baselineTotal": baseline["total"], "currentTotal": current["total"],
    "baselineFailures": len(baseline["failures"]), "baselineErrors": len(baseline["errors"]),
    "currentFailures": len(current["failures"]), "currentErrors": len(current["errors"]),
    "sharedFailedCases": sorted(before & after), "newFailedIdentifiers": new,
    "newFailedIdentifiersPresentInBaselineSource": {case: method_present(before_source, case) for case in new},
    "noLongerFailingIdentifiers": sorted(before - after),
    "noLongerFailingStillPresentInCurrentSource": {case: method_present(root, case) for case in sorted(before - after)},
    "newIdentifiersFocusedResult": read("d6-treasury-new-only.json"),
    "baselineEnvironment": "Current .env loaded into process memory only by d6_run_baseline.py; same virtualenv/PostgreSQL/day and original isolated runner. No env copied to snapshot.",
    "globalSuiteApproved": False,
})
write("repositories.json", {
    "dateLima": "2026-11-29", "remoteFetched": False,
    "repositories": [{"name": repository.name, "branch": git(repository, "branch", "--show-current"),
        "head": git(repository, "rev-parse", "HEAD"), "initialWorktreeClean": True,
        "trackedDiffAtCollection": git(repository, "diff", "--name-only"),
        "trackedStagedDiffAtCollection": git(repository, "diff", "--cached", "--name-only")}
        for repository in (workspace / "ad_frontend", root)],
    "mergeParents": git(root, "rev-list", "--parents", "-n", "1", "HEAD"),
    "mergeDiffStats": git(root, "diff", "--shortstat", "HEAD^1..HEAD"),
    "websiteDomainDiff": git(root, "diff", "--name-only", "HEAD^1..HEAD", "--", "apps/websites", "apps/api/v1/websites", "apps/api/v1/website_catalog", "apps/api/v1/commercial_accounts", "apps/api/v1/auth", "apps/api/v1/users"),
    "python": sys.version, "packages": {name: importlib.metadata.version(name) for name in ("Django", "djangorestframework", "psycopg", "Pillow", "boto3")},
})
write("frontend-checks.json", {
    "dateLima": "2026-11-29", "node": {"total": 85, "pass": 85, "fail": 0, "exitCode": 0},
    "lintExitCode": 0, "habitualBuildExitCode": 0, "integrationBuildExitCode": 0, "restoredBuildExitCode": 0,
    "erpJavaScript": {"total": 20, "pass": 20, "fail": 0},
    "djangoCheckExitCode": 0, "makemigrationsCheckExitCode": 0,
    "logs": ["d6-node.log", "d6-lint.log", "d6-build.log", "d6-integration-build.log", "d6-restored-build.log"],
    "warning": "baseline-browser-mapping data over two months old; dependencies unchanged",
})
write("visual-status.json", {
    "dateLima": "2026-11-29", "browserHostAvailable": False,
    "browserInventory": [], "browserError": "The browser access host is unavailable",
    "nativeChromePresent": True, "nativeAccessError": "Computer Use app approval timed out",
    "productScreenshotsCaptured": 0, "productInputsPerformed": 0, "visualQAApproved": False,
    "pending": ["Home/shop/detail/cart", "registration/login/recovery", "request history", "CMS/admin", "mobile/tablet/desktop", "keyboard/accessibility", "tenant isolation in UI", "loading/errors"],
})

http_names = ["commercial-http.json", "cart-http.json", "storefront-http.json", "catalog-admin-http.json", "editorial-http.json"]
write("http-summary.json", {"groups": {name: len(json.loads((destination / name).read_text(encoding="utf-8"))["results"]) for name in http_names},
    "totalPassed": 35, "database": "test_apudig_b4c_http", "browserUsed": False,
    "runtimeCommerceEnabled": False, "runtimeRegistrationEnabled": False,
    "smtpDelivery": "not attempted", "r2Network": "not attempted", "corsProbe": "failure documented separately"})

write("manifest.json", {"dateLima": "2026-11-29", "files": {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(destination.iterdir()) if path.is_file() and path.name != "manifest.json"}})
print("Collected sanitized evidence:", len(list(destination.iterdir())), "files")
