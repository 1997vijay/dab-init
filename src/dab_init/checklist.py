"""The one-time steps left after dab-init: GitHub, Databricks identities, secrets, catalogs."""

from __future__ import annotations


def checklist(answers: dict, *, git_done: bool, deps_done: bool) -> str:
    """The next steps in Markdown, for docs/CICD_SETUP.md."""
    parts = []
    for number, (text, lines) in enumerate(next_steps(answers, git_done=git_done, deps_done=deps_done), 1):
        parts.append(f"{number}. {text}")
        if lines:
            parts[-1] += ":\n\n   ```\n" + "".join(f"   {line}\n" for line in lines) + "   ```\n"
    return "\n".join(parts)


def next_steps(answers: dict, *, git_done: bool, deps_done: bool) -> list[tuple[str, list[str]]]:
    """What is left to do for this project's answers: each step with the lines to copy."""
    project = answers.get("project_name", "the project")
    branch = answers.get("dev_branch", "develop")
    dev_host = answers.get("dev_host", "<dev-workspace-url>")
    prod_host = answers.get("prod_host", "<prod-workspace-url>")
    staging = answers.get("include_staging") == "yes"
    staging_host = answers.get("staging_host", "<staging-workspace-url>")
    branches = f"{branch} staging" if staging else branch
    setup = "docs/CICD_SETUP.md steps 1, 3 and 4"
    if answers.get("ci_auth") == "oidc":
        sign_in = f"and `DATABRICKS_CLIENT_ID`, and a federation policy for each deploy service principal ({setup})"
    else:
        sign_in = ("and `DATABRICKS_CLIENT_ID`, and the secret `DATABRICKS_CLIENT_SECRET`: an OAuth secret of that "
                   f"environment's deploy service principal ({setup})")
    steps: list[tuple[str, list[str]]] = []
    if not git_done:
        steps.append(("Make it a git repository", ["git init -b main", "git add -A", f'git commit -m "Create {project}"']
                      + [f"git branch {name}" for name in branches.split()]))
    if not deps_done:
        if answers.get("package_manager") == "pip":
            steps.append(("Install the dependencies with Python 3.12 (on macOS and Linux: `python3.12` and `.venv/bin/python`)",
                          ["py -3.12 -m venv .venv", r".venv\Scripts\python -m pip install -r requirements-dev.txt -e ."]))
        else:
            steps.append(("Install the dependencies", ["uv sync"]))
    hosts = [("dev", dev_host)] + ([("staging", staging_host)] if staging else []) + [("prod", prod_host)]
    steps += [
        (f"Create the GitHub repository and push {'the branches' if staging else 'both branches'}",
         ["git remote add origin <repository-url>", f"git push -u origin main {branches}"]),
        (f"In GitHub, create the environments {'dev, staging and prod' if staging else 'dev and prod'}. Each needs the "
         f"variables `DATABRICKS_HOST` {sign_in}", [f"{env}: DATABRICKS_HOST = {host}" for env, host in hosts]),
        ("Add required reviewers to the staging and prod environments if their deploys need an approval" if staging
         else "Add required reviewers to the prod environment if prod deploys need an approval", []),
    ]
    if "include_job" in answers:
        steps.append(("Create the secret scopes, each in its own workspace",
                      [f"databricks secrets create-scope {project}-{env}" for env, _ in hosts]))
    names = list(dict.fromkeys([answers.get("dev_catalog", "<dev-catalog>")]
                               + ([answers.get("staging_catalog", "<staging-catalog>")] if staging else [])
                               + [answers.get("prod_catalog", "<prod-catalog>")]))
    if len(names) == 1:
        catalogs = f"the catalog {names[0]} exists"
    else:
        catalogs = f"the catalogs {', '.join(names[:-1])} and {names[-1]} exist"
    if answers.get("setup_catalog") == "yes":
        groups = [g for g in (answers.get("developers_group"), answers.get("readers_group")) if g and g != "none"]
        steps.append(("Let the deploy service principals create the catalogs: a metastore admin runs the GRANT CREATE "
                      "CATALOG in docs/CICD_SETUP.md step 2. The first deploy then creates them", []))
        steps.append((f"Create the account group{'s' if len(groups) != 1 else ''} {' and '.join(groups)}, "
                      "and check who gets what in src/config/setup_catalog.json" if groups else
                      "Check that the groups in src/config/setup_catalog.json exist at account level", []))
    else:
        steps.append((f"Check that {catalogs} and the deploy service principals have the grants in docs/CICD_SETUP.md "
                      "step 2", []))
    steps.append(("Before the first prod deploy, validate it, and run check_bundle (the Copilot data-engineering agents)",
                  [f"databricks bundle validate -t {env}" for env, _ in hosts[1:]]))
    return steps
