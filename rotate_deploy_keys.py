#!/usr/bin/env python3
"""
Rotate CircleCI deploy keys for GitHub projects.

Performs end-to-end key rotation:
  1. Lists deploy keys from CircleCI (v1.1 API)
  2. Matches and deletes stale keys from GitHub (deploy keys API)
  3. Deletes the key from CircleCI
  4. Creates a new deploy key in CircleCI (which registers it in GitHub)

Projects are loaded from a text file (projects.txt) or discovered
automatically via the CircleCI API.

Supports --dry-run for safe previewing before making changes.

Requirements:
  - Python 3.8+ (no additional packages needed)
  - CIRCLE_TOKEN: CircleCI personal API token
    https://circleci.com/docs/managing-api-tokens/
  - GITHUB_TOKEN: GitHub personal access token with repo scope
    https://github.com/settings/tokens
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from urllib.parse import quote

CCI_API = "https://circleci.com/api/v1.1"
GH_API = "https://api.github.com"


def get_tokens():
    cci_token = os.environ.get("CIRCLE_TOKEN")
    gh_token = os.environ.get("GITHUB_TOKEN")

    missing = []
    if not cci_token:
        missing.append(
            "  CIRCLE_TOKEN - generate at https://app.circleci.com/settings/user/tokens"
        )
    if not gh_token:
        missing.append(
            "  GITHUB_TOKEN - generate at https://github.com/settings/tokens (needs repo scope)"
        )

    if missing:
        print(
            "Error: Missing required environment variables:\n"
            + "\n".join(missing)
            + "\n\nExport them before running:\n"
            "  export CIRCLE_TOKEN=\"...\"\n"
            "  export GITHUB_TOKEN=\"...\"",
            file=sys.stderr,
        )
        sys.exit(1)

    return cci_token, gh_token


def cci_request(method, path, token, body=None):
    url = f"{CCI_API}{path}"
    headers = {
        "Circle-Token": token,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    data = json.dumps(body).encode() if body else None
    req = Request(url, data=data, headers=headers, method=method)

    try:
        with urlopen(req) as resp:
            return json.loads(resp.read().decode())
    except HTTPError as e:
        error_body = e.read().decode() if e.fp else ""
        print(f"  [CircleCI] API error {e.code} on {method} {path}: {error_body}", file=sys.stderr)
        return None


def gh_request(method, path, token, body=None):
    url = f"{GH_API}{path}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if body:
        headers["Content-Type"] = "application/json"
    data = json.dumps(body).encode() if body else None
    req = Request(url, data=data, headers=headers, method=method)

    try:
        with urlopen(req) as resp:
            raw = resp.read().decode()
            return json.loads(raw) if raw else None
    except HTTPError as e:
        error_body = e.read().decode() if e.fp else ""
        print(f"  [GitHub] API error {e.code} on {method} {path}: {error_body}", file=sys.stderr)
        return None


def load_projects_file(filepath, org, vcs):
    """Load repo names from a plain text file. One repo per line, # for comments."""
    path = Path(filepath)
    if not path.exists():
        print(f"Error: Projects file not found: {filepath}", file=sys.stderr)
        sys.exit(1)

    repos = []
    with open(path) as f:
        for line in f:
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            repos.append({"username": org, "reponame": stripped})

    return repos


def get_followed_projects(cci_token, org):
    """GET /api/v1.1/projects, filtered to the given org."""
    projects = cci_request("GET", "/projects", cci_token)
    if not projects:
        return []
    return [p for p in projects if p.get("username", "").lower() == org.lower()]


def cci_list_checkout_keys(cci_token, vcs_type, username, reponame):
    path = f"/project/{vcs_type}/{username}/{reponame}/checkout-key"
    result = cci_request("GET", path, cci_token)
    return result if isinstance(result, list) else []


def cci_delete_checkout_key(cci_token, vcs_type, username, reponame, fingerprint):
    encoded_fp = quote(fingerprint, safe="")
    path = f"/project/{vcs_type}/{username}/{reponame}/checkout-key/{encoded_fp}"
    return cci_request("DELETE", path, cci_token)


def cci_create_checkout_key(cci_token, vcs_type, username, reponame, key_type="deploy-key"):
    path = f"/project/{vcs_type}/{username}/{reponame}/checkout-key"
    return cci_request("POST", path, cci_token, {"type": key_type})


def gh_list_deploy_keys(gh_token, owner, repo):
    """GET /repos/{owner}/{repo}/keys - paginated."""
    keys = []
    page = 1
    while True:
        result = gh_request("GET", f"/repos/{owner}/{repo}/keys?per_page=100&page={page}", gh_token)
        if not result:
            break
        keys.extend(result)
        if len(result) < 100:
            break
        page += 1
    return keys


def gh_delete_deploy_key(gh_token, owner, repo, key_id):
    return gh_request("DELETE", f"/repos/{owner}/{repo}/keys/{key_id}", gh_token)


def find_gh_key_by_public_key(gh_keys, public_key):
    """Match a CircleCI public key to a GitHub deploy key entry."""
    cci_key_stripped = public_key.strip()
    for gh_key in gh_keys:
        if gh_key.get("key", "").strip() == cci_key_stripped:
            return gh_key
    return None


def rotate_project(cci_token, gh_token, vcs_type, username, reponame, dry_run=False):
    """Rotate deploy keys for a single project. Returns audit log entries."""
    project_slug = f"{vcs_type}/{username}/{reponame}"
    logs = []

    cci_keys = cci_list_checkout_keys(cci_token, vcs_type, username, reponame)
    deploy_keys = [k for k in cci_keys if k.get("type") == "deploy-key"]

    if not deploy_keys:
        logs.append({"project": project_slug, "action": "skip", "reason": "no deploy keys found"})
        return logs

    gh_keys = gh_list_deploy_keys(gh_token, username, reponame)

    for key in deploy_keys:
        fp = key["fingerprint"]
        public_key = key.get("public_key", "")
        created = key.get("time", "unknown")

        gh_match = find_gh_key_by_public_key(gh_keys, public_key)

        if gh_match:
            gh_key_id = gh_match["id"]
            logs.append({
                "project": project_slug,
                "action": "github-delete" if not dry_run else "dry-run-github-delete",
                "github_key_id": gh_key_id,
                "github_key_title": gh_match.get("title", ""),
                "fingerprint": fp,
            })
            if not dry_run:
                gh_delete_deploy_key(gh_token, username, reponame, gh_key_id)
                time.sleep(0.3)
        else:
            logs.append({
                "project": project_slug,
                "action": "github-skip",
                "reason": "no matching GitHub deploy key found",
                "fingerprint": fp,
            })

        logs.append({
            "project": project_slug,
            "action": "circleci-delete" if not dry_run else "dry-run-circleci-delete",
            "fingerprint": fp,
            "original_created_at": created,
        })
        if not dry_run:
            cci_delete_checkout_key(cci_token, vcs_type, username, reponame, fp)
            time.sleep(0.3)

    if not dry_run:
        result = cci_create_checkout_key(cci_token, vcs_type, username, reponame)
        if result:
            logs.append({
                "project": project_slug,
                "action": "circleci-create",
                "fingerprint": result.get("fingerprint", "unknown"),
                "created_at": result.get("time", "unknown"),
            })
        else:
            logs.append({"project": project_slug, "action": "circleci-create-failed"})
    else:
        logs.append({"project": project_slug, "action": "dry-run-circleci-create"})

    return logs


def main():
    parser = argparse.ArgumentParser(
        description="Rotate CircleCI deploy keys for GitHub projects (end-to-end).",
        epilog="Examples:\n"
               "  %(prog)s --org MyOrg --projects-file projects.txt --dry-run\n"
               "  %(prog)s --org MyOrg --projects-file projects.txt --output audit.json\n"
               "  %(prog)s --org MyOrg --dry-run\n"
               "  %(prog)s --org MyOrg --project my-repo\n",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--org", required=True, help="GitHub org name (e.g., MyOrg)")
    parser.add_argument("--projects-file", help="Text file with one repo name per line (see projects.txt)")
    parser.add_argument("--project", help="Rotate a single repo")
    parser.add_argument("--vcs", default="github", help="VCS type (default: github)")
    parser.add_argument("--dry-run", action="store_true", help="Preview actions without making changes")
    parser.add_argument("--output", help="Write JSON audit log to file")
    args = parser.parse_args()

    cci_token, gh_token = get_tokens()
    audit_log = []
    timestamp = datetime.now(timezone.utc).isoformat()

    org = args.org
    vcs = args.vcs

    if args.projects_file:
        project_list = load_projects_file(args.projects_file, org, vcs)
        print(f"Deploy Key Rotation: {org} (from {args.projects_file})")
        print(f"Projects loaded: {len(project_list)}")
    elif args.project:
        project_list = [{"username": org, "reponame": args.project}]
        print(f"Deploy Key Rotation: {org}/{args.project}")
    else:
        print(f"Deploy Key Rotation: {org}")
        print(f"Fetching followed projects for {org}...")
        project_list = get_followed_projects(cci_token, org)
        print(f"Found {len(project_list)} projects")

    print(f"Mode: {'DRY RUN' if args.dry_run else 'LIVE'}")
    print(f"Timestamp: {timestamp}")
    print("-" * 60)

    if not project_list:
        print("No projects to process.")
        return

    for proj in project_list:
        username = proj["username"]
        reponame = proj["reponame"]
        slug = f"{vcs}/{username}/{reponame}"
        print(f"\n  {slug}")

        logs = rotate_project(cci_token, gh_token, vcs, username, reponame, dry_run=args.dry_run)
        audit_log.extend(logs)

        for entry in logs:
            action = entry.get("action", "")
            fp = entry.get("fingerprint", "")
            reason = entry.get("reason", "")
            gh_id = entry.get("github_key_id", "")
            detail = f" [{fp}]" if fp else ""
            detail += f" (gh key {gh_id})" if gh_id else ""
            detail += f" ({reason})" if reason else ""
            print(f"    {action}{detail}")

    print(f"\n{'=' * 60}")
    print(f"Total actions: {len(audit_log)}")

    if args.output:
        report = {
            "timestamp": timestamp,
            "org": org,
            "vcs_type": vcs,
            "dry_run": args.dry_run,
            "actions": audit_log,
        }
        with open(args.output, "w") as f:
            json.dump(report, f, indent=2)
        print(f"Audit log written to {args.output}")


if __name__ == "__main__":
    main()
