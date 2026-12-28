"""The one-time steps left after dab-init: GitHub, Databricks identities, secrets, catalogs."""

from __future__ import annotations


def checklist(answers: dict, *, git_done: bool, deps_done: bool) -> str:
    """Numbered next steps for this project's answers (plain ASCII, for any terminal)."""
    project = answers.get("project_name", "the project")
    branch = answers.get("dev_branch", "develop")
    dev_host = answers.get("dev_host", "<dev-workspace-url>")
    prod_host = answers.get("prod_host", "<prod-workspace-url>")
    staging = answers.get("include_staging") == "yes"
    staging_host = answers.get("staging_host", "<staging-workspace-url>")
    branches = f"{branch} staging" if staging else branch
    if answers.get("ci_auth") == "oidc":
        sign_in = ("and a federation policy for each deploy service principal (docs/CICD_SETUP.md steps 1, 3 and 4)")
    else:
        sign_in = ("and the environment secret DATABRICKS_CLIENT_SECRET: an OAuth secret of that environment's deploy "
                   "service principal (docs/CICD_SETUP.md steps 1, 3 and 4)")
    steps = []
    if not git_done:
        steps.append(f'Make it a git repository: git init -b main, git add -A, git commit -m "Create {project}", '
                     f"git branch {branch}" + (", git branch staging" if staging else ""))
    if not deps_done:
        if answers.get("package_manager") == "pip":
            steps.append("Install the dependencies with Python 3.12: py -3.12 -m venv .venv (or python3.12 -m venv "
                         ".venv), then .venv's python -m pip install -r requirements-dev.txt -e .")
        else:
            steps.append("Install the dependencies: uv sync")
    steps += [
        f"Create the GitHub repository and push {'the branches' if staging else 'both branches'}: git remote add "
        f"origin <repository-url>, then git push -u origin main {branches}",
        (f"In GitHub, create the environments dev, staging and prod with the variables DATABRICKS_HOST ({dev_host}, "
         f"{staging_host} and {prod_host})" if staging else
         f"In GitHub, create the environments dev and prod with the variables DATABRICKS_HOST ({dev_host} and "
         f"{prod_host})") + f" and DATABRICKS_CLIENT_ID, {sign_in}",
        "Add required reviewers to the staging and prod environments if their deploys need an approval" if staging
        else "Add required reviewers to the prod environment if prod deploys need an approval",
    ]
    if "include_job" in answers:
        if staging:
            steps.append(f"Create the secret scopes {project}-dev, {project}-staging and {project}-prod: databricks "
                         f"secrets create-scope {project}-dev (and -staging and -prod, in their workspaces)")
        else:
            steps.append(f"Create the secret scopes {project}-dev and {project}-prod: databricks secrets create-scope "
                         f"{project}-dev (and -prod, in the prod workspace)")
    names = list(dict.fromkeys([answers.get("dev_catalog", "<dev-catalog>")]
                               + ([answers.get("staging_catalog", "<staging-catalog>")] if staging else [])
                               + [answers.get("prod_catalog", "<prod-catalog>")]))
    if len(names) == 1:
        catalogs = f"the catalog {names[0]} exists"
    else:
        catalogs = f"the catalogs {', '.join(names[:-1])} and {names[-1]} exist"
    if answers.get("setup_catalog") == "yes":
        groups = [g for g in (answers.get("developers_group"), answers.get("readers_group")) if g and g != "none"]
        steps.append("Let the deploy service principals create the catalogs: a metastore admin runs the GRANT CREATE "
                     "CATALOG in docs/CICD_SETUP.md step 2. The first deploy then creates them")
        steps.append(f"Create the account group{'s' if len(groups) != 1 else ''} {' and '.join(groups)}, "
                     "and check who gets what in src/config/setup_catalog.json" if groups else
                     "Check that the groups in src/config/setup_catalog.json exist at account level")
    else:
        steps.append(f"Check that {catalogs} and the deploy service principals have the grants in docs/CICD_SETUP.md "
                     "step 2")
    steps += [
        ("Then run databricks bundle validate -t staging and databricks bundle validate -t prod" if staging else
         "Then run databricks bundle validate -t prod")
        + ", and check_bundle (the Copilot data-engineering agents) before the first prod deploy",
    ]
    return "Next steps:\n" + "\n".join(f"  {n}. {step}" for n, step in enumerate(steps, 1))
