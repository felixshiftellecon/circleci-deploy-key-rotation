# Deploy Key Rotation Script

End-to-end rotation of CircleCI oAuth deploy keys. For each project the script:

1. Lists current deploy keys from CircleCI
2. Matches and deletes the stale key from **GitHub** (deploy keys API)
3. Deletes the key from **CircleCI**
4. Creates a new deploy key in CircleCI (which automatically registers it in GitHub)

## Prerequisites

- **Python 3.8+** (no additional packages needed)
- **CIRCLE_TOKEN**: CircleCI personal API token
  - Generate at: https://app.circleci.com/settings/user/tokens
  - Must be a **user token** (project tokens cannot create keys)
- **GITHUB_TOKEN**: GitHub personal access token with `repo` scope
  - Generate at: https://github.com/settings/tokens

## Setup

```bash
export CIRCLE_TOKEN="your-circleci-token"
export GITHUB_TOKEN="your-github-token"
```

## Quick Start

### 1. Edit the project list

Open `projects.txt` and add one repo name per line:

```
ios-app
android-app
# web-frontend
```

Lines starting with `#` are ignored.

### 2. Dry run

Always preview first:

```bash
python3 rotate_deploy_keys.py --org MyOrg --projects-file projects.txt --dry-run
```

### 3. Execute

```bash
python3 rotate_deploy_keys.py --org MyOrg --projects-file projects.txt --output audit.json
```

The `--output` flag writes a JSON audit log with timestamps, fingerprints, and actions taken on both CircleCI and GitHub.

## Alternative: Auto-discover or single project

```bash
# Auto-discover all followed projects in the org
python3 rotate_deploy_keys.py --org MyOrg --dry-run

# Rotate a single project
python3 rotate_deploy_keys.py --org MyOrg --project my-repo --dry-run
```

## What Happens During Rotation

For each deploy key on each project:

| Step | API | Action |
|------|-----|--------|
| 1 | CircleCI v1.1 | List checkout keys to get public key + fingerprint |
| 2 | GitHub | Match public key to a GitHub deploy key and delete it |
| 3 | CircleCI v1.1 | Delete the checkout key |
| 4 | CircleCI v1.1 | Create a new deploy key (auto-registers in GitHub) |

## Notes

- **Followed projects only**: When using `--org` without `--projects-file`, the script can only discover projects that the API token owner has followed in CircleCI. If a project isn't showing up, either follow it in the CircleCI UI first or add it to `projects.txt` explicitly.
- SHA-256 fingerprints are URL-encoded automatically
- Orgs using GitHub OAuth with SAML SSO may need an [additional authorization step](https://docs.github.com/en/enterprise-cloud@latest/authentication/authenticating-with-saml-single-sign-on/authorizing-an-ssh-key-for-use-with-saml-single-sign-on#authorizing-an-ssh-key) after key creation
- For a longer-term solution, consider the [GitHub App integration](https://circleci.com/docs/github-apps-integration/) which uses short-lived tokens instead of persistent deploy keys

## Files

| File | Description |
|------|-------------|
| `rotate_deploy_keys.py` | Main rotation script |
| `projects.txt` | Project list: one repo name per line |
| `README.md` | This file |
