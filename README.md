# dab-init

Start a Databricks bundle project with CI/CD, shared settings code and tests ready, or add those pieces to a
project you already have.

dab-init wraps `databricks bundle init` with its own templates, so its questions work like the ones in the
CLI's `default-python` template. On top of the bundle it writes:

- **GitHub Actions workflows**: a push to `develop` deploys dev and a push to `main` deploys prod. An optional
  `staging` branch deploys a staging workspace. Prod and staging show the plan and deploy exactly that plan.
- **`src/setup_catalog.py`**: a job that creates each environment's catalog, schemas and volumes and gives every group its
  access, with different grants for dev and prod. The lists are in `src/config/setup_catalog.json`. The workflows run it before
  each deploy.
- **`docs/CICD_SETUP.md`**: the one-time setup (service principals, grants, GitHub environments, sign-in),
  filled in with your project's names and values.
- **`src/common/`**: a logger, Spark/dbutils helpers and `Settings(spark)`, which picks the dev,
  staging or prod values from `src/config/settings.json`. Notebooks need no widgets: the job passes its environment.
- Offline tests, an optional sample job and Lakeflow pipeline, and `AGENTS.md` for coding agents.

It never deploys, never edits your `databricks.yml` and never pushes to GitHub.

## Requirements

| Tool | Version | Needed for |
|---|---|---|
| Python | 3.10 or newer | running dab-init (standard library only, no dependencies) |
| [Databricks CLI](https://docs.databricks.com/dev-tools/cli/install.html) | 1.20.0 or newer | rendering the templates, and deploying the project |
| git | any recent | `dab-init new` creates the repository |
| [uv](https://docs.astral.sh/uv/getting-started/installation/) | any recent | uv projects (the default) |
| Python 3.12 | | pip projects (it matches Databricks Connect 16.4) |

For the CI/CD part you also need:
- a GitHub repository;
- one Databricks service principal per environment (dev, prod, and staging if you use it);
- either an OAuth secret for each service principal, or a Databricks account admin to create OIDC federation
  policies.

The generated `docs/CICD_SETUP.md` walks through all of it.

## Install

```powershell
uv tool install git+https://github.com/1997vijay/dab-init
```

Or with pip:

```powershell
pip install git+https://github.com/1997vijay/dab-init
```

Check it with `dab-init --version`. If the `dab-init` command isn't found (Python's Scripts folder isn't on
PATH), `python -m dab_init` does the same thing. To upgrade, run `uv tool upgrade dab-init`, or the pip command
again with `--upgrade`.

Sign in to your dev workspace once, so the questions can offer its URL:

```powershell
databricks auth login --host https://<your-dev-workspace>
```

## Quick start

```powershell
cd D:\Projects
dab-init new
cd my_project
databricks bundle deploy -t dev
```

`dab-init new` ends with a numbered list of the one-time steps left (GitHub environments, service principals,
secret scopes, catalog grants). The same list is added to the end of `docs/CICD_SETUP.md`.

## Usage

```text
dab-init new [OUTPUT_DIR]          create a project
dab-init add workflows             add the GitHub Actions workflows and docs/CICD_SETUP.md
dab-init add common                add src/common/, src/config/ and tests/common/
dab-init add catalog               add the job that creates the catalog, schemas and grants
dab-init add volume NAME           add a Unity Catalog volume for files
dab-init add job NAME              add a job and its notebook or Python file
dab-init add ai-gateway            add Unity AI Gateway provider and model services
dab-init add genie NAME            add a Genie space and tools/genie_sync.py
dab-init --version
```

### `dab-init new`

It asks:

| Question | Default |
|---|---|
| Project name | `my_project` |
| Include a job that runs a notebook? | yes |
| Include a Lakeflow declarative pipeline? | no |
| Use serverless compute? | yes |
| Package manager | uv (or pip) |
| Dev workspace URL | the workspace you are signed in to |
| Prod workspace URL | the dev URL |
| Dev catalog / Prod catalog | `dev` / `prod` |
| Deploy a staging workspace from the staging branch? | no |
| Staging workspace URL / Staging catalog (only with staging) | the prod URL / `staging` |
| Your team's group (full use of dev, read-only in prod) | `data-engineers` |
| Create the catalogs, schemas, volumes and grants with a setup job? | yes |
| Schemas to create (only with the setup job) | `raw,silver,gold` |
| Read-only group for the last schema in prod (only with the setup job) | none |
| Volumes to create, as `schema.volume`: `raw.landing,raw.checkpoint,gold.exports` (only with the setup job) | none |
| Add a volume for files, in the project's own schema? / Volume name (only without the setup job) | no / `landing` |
| Branch whose merges deploy the dev workspace | `develop` |
| Run lint, tests and a dev plan on pull requests? | no |
| How GitHub Actions signs in to Databricks | `secret` (or `oidc`) |

Then it:

1. renders the project into an empty temp folder and moves `<project_name>` into the output folder (it stops if
   a folder with that name is already there);
2. runs `git init` with `main`, your dev branch (and `staging`, with staging) and one first commit, locally;
3. installs the dependencies (`uv sync`, or a `.venv` with pip and Python 3.12) and runs `tests/common`;
4. with `--validate`, runs `databricks bundle validate -t dev`;
5. prints the one-time steps left and adds them to `docs/CICD_SETUP.md`.

| Option | What it does |
|---|---|
| `--profile NAME` | the Databricks CLI profile to use; its host is the default dev workspace |
| `--config-file answers.json` | take the answers from a file, with no questions (for scripts) |
| `--no-git` | don't create a git repository |
| `--no-sync` | don't install dependencies or run the tests |
| `--validate` | run `databricks bundle validate -t dev` at the end |

An answers file uses the question keys. Any key left out takes its default:

```json
{
  "project_name": "orders_feed",
  "dev_host": "https://dev-workspace.cloud.databricks.com",
  "prod_host": "https://prod-workspace.cloud.databricks.com",
  "dev_catalog": "dev",
  "prod_catalog": "prod",
  "include_staging": "yes",
  "staging_host": "https://staging-workspace.cloud.databricks.com",
  "staging_catalog": "staging",
  "developers_group": "SALES_DEVELOPER",
  "setup_catalog": "yes",
  "schemas": "raw,silver,gold",
  "readers_group": "SALES_READER",
  "volumes": "raw.landing,raw.checkpoint",
  "include_job": "yes",
  "include_pipeline": "no",
  "serverless": "yes",
  "package_manager": "uv",
  "dev_branch": "develop",
  "pr_checks": "yes",
  "ci_auth": "secret"
}
```

Inside an existing git repository (a monorepo), `new` makes no repository and no commit. The workflows go to
the repository root as `deploy-dev-<project>.yml`, `deploy-prod-<project>.yml` and so on, set to run in the
project's folder.

### `dab-init add ...`

Run these in the bundle folder, or pass `--project <folder>`. Every `add` command asks its questions first
(Enter takes the default in brackets), then shows what it is about to write and asks once:

```text
About to write:
  resources/ai_gateway.yml
With:
  providers: both
  anthropic model: claude-sonnet-5-5
  ...
Write these files? (yes, no) [yes]:
```

If you answer `no`, nothing is written. A file that already exists is skipped, and the confirm step says so.
Run the same command again with `--force` to replace exactly those files. Invalid answers are asked again;
after three tries the command stops without writing anything.

- **`add workflows`**:
  - asks for the workspace URLs and catalogs it can't read from `databricks.yml`, the dev branch, PR checks,
    the GitHub sign-in and staging;
  - works out uv or pip and writes the workflows at the git repository root;
  - checks the production targets against the house rules and prints the YAML to paste for each finding;
  - if you choose staging and the bundle has no `staging` target, prints one to paste.
- **`add common`**:
  - writes `src/common/`, its tests and `src/config/settings.json`;
  - fills `settings.json` from the targets in `databricks.yml`, staging included;
  - names the jobs that don't pass `env` yet, with the YAML to paste;
  - `--force` renews `src/common/` and its tests. An existing `settings.json` is never replaced;
  - in a project of dab-init 0.7 or older, `common/` and `config/` are in `src/<package>/`. `--force` moves them to `src/`,
    changes the imports (`from my_project.common import` becomes `from common import`) and the paths in your files, and lists
    all of it before it asks. The other `add` commands ask you to do this first. Projects of 0.3 or older kept the values
    in `settings.py`: copy the ones you added to `src/config/settings.json`.
- **`add catalog`**:
  - asks for the schemas, your team's group and an optional read-only group;
  - asks which volumes to create, as `schema.volume`;
  - writes `src/setup_catalog.py`, its job and its tests, and `src/config/setup_catalog.json`, with grants for each target
    the bundle has;
  - `--force` renews the script, the job and the tests. It never replaces an existing `setup_catalog.json`. In a project of
    dab-init 0.6 or older it moves the lists from the script into that file;
  - run `dab-init add workflows --force` afterwards, so GitHub Actions runs the job before each deploy.
- **`add volume NAME`**:
  - in a project with the setup job, writes nothing and shows the line to add to `setup_catalog.json`: the job skips a
    volume that already exists, and a deploy fails on it;
  - otherwise asks for the schema: by default the bundle's own;
  - then writes `resources/NAME.volume.yml`, a managed volume that the bundle refuses to delete outside dev;
  - where the bundle has a target in development mode, gives each deployer their own volume there.
- **`add job NAME`**:
  - asks for a notebook or a Python file, serverless or a job cluster, and an optional daily schedule;
  - adds `common/` too when the project has none yet;
  - refuses a name already used by a job.
- **`add ai-gateway`**:
  - asks for the providers (OpenAI, Anthropic or both), the chat model for each, the primary provider, and the
    name of the Unity Catalog secret that holds each API key;
  - then the schema for the services, the service names and rate limits, an optional OpenAI embedding service,
    and the group allowed to call them;
  - writes your answers into `resources/ai_gateway.yml` as they are. In development mode each service name
    gets `dev_<you>_` in front;
  - asks for secret names only: it never asks for or handles an API key.
- **`add genie NAME`**:
  - asks for a title, a description, the tables, the SQL warehouse and the group that can run the space in
    prod;
  - the bundle creates the space in every target. Tune it in the UI, then run
    `python tools/genie_sync.py NAME --space-id <id>` to write the definition back with the right catalog and
    schema references.

## The generated project

```text
my_project/
├── databricks.yml                 the bundle: dev, [staging,] prod targets
├── resources/
│   ├── setup_catalog.job.yml      creates the catalog, schemas, volumes and grants
│   ├── my_project.schema.yml      a schema resource (with a pipeline, or without the setup job)
│   ├── landing.volume.yml         a volume for files (optional)
│   ├── my_project_job.job.yml     the sample job (optional)
│   └── my_project_etl.pipeline.yml  the Lakeflow pipeline (optional)
├── src/
│   ├── my_project/                your project's own Python code
│   ├── common/                    logger.py, runtime.py, settings.py
│   ├── config/                    settings.json: each environment's catalog, secret scope and your own values
│   │                              setup_catalog.json: the schemas, the volumes and the grants per environment
│   ├── setup_catalog.py           the class that creates and grants what setup_catalog.json lists
│   └── my_project_job.py          the job's notebook or Python file
├── tests/                         offline tests (tests/common runs without a workspace)
├── .github/workflows/             deploy-dev.yml, deploy-prod.yml [, deploy-staging.yml, pr-checks.yml]
├── docs/CICD_SETUP.md             the one-time CI/CD setup, with this project's values
├── AGENTS.md                      the project's conventions, for coding agents
├── pyproject.toml, README.md, .vscode/
└── .dab-init.json                 the answers and the dab-init version (no secrets)
```

### Targets, branches and workspaces

| Target | Mode | Deployed by | When |
|---|---|---|---|
| `dev` (the default) | development: `[dev <who>]` names, `dev_<who>_` schemas, schedules paused | you, from your laptop; and GitHub Actions as the dev deploy service principal | push to `develop` |
| `staging` (optional) | production | GitHub Actions as the staging deploy service principal | push to `staging` |
| `prod` | production | GitHub Actions as the prod deploy service principal | push to `main` |

- **Folder:** every deploy goes into the deployer's own folder,
  `root_path: /Workspace/Users/${workspace.current_user.userName}/${bundle.name}/${bundle.target}`.
- **Runs as:** jobs and pipelines run as whoever deployed them (no `run_as`).
- **Prod and staging permissions:** `CAN_MANAGE` goes to `${workspace.current_user.userName}` as a service
  principal, so a person deploying them from a laptop fails on purpose.
- **Deploy workflow:** the prod and staging workflows validate, save a plan, show it in the run summary, and
  deploy exactly that plan. They stop on deletes unless re-run with `auto_approve`. Add required reviewers to
  the GitHub environment to approve each deploy.

### Catalog, schemas and grants

`src/config/setup_catalog.json` lists what to create and who can do what in each environment. The top of
`src/setup_catalog.py` explains the format; you never edit the script itself.

```json
{
  "schemas": ["raw", "silver", "gold"],
  "volumes": {
    "raw": ["landing", "checkpoint"]
  },
  "grants": {
    "dev": {
      "catalog": {
        "SALES_DEVELOPER": ["ALL PRIVILEGES"]
      }
    },
    "prod": {
      "catalog": {
        "SALES_DEVELOPER": ["USE CATALOG", "USE SCHEMA", "SELECT", "READ VOLUME"],
        "SALES_READER": ["USE CATALOG"]
      },
      "schemas": {
        "gold": {
          "SALES_READER": ["USE SCHEMA", "SELECT"]
        }
      }
    }
  }
}
```

- **Catalog names** are not in it: the job gets its catalog from `databricks.yml`.
- **Volumes** are created when they are missing, so one that somebody made by hand is no problem. `"volumes":
  {"raw.landing": {group: [...]}}` in an environment's grants gives a group access to one volume.
- **Moving a volume out of the bundle:** don't just delete its YAML. The next deploy then deletes the volume and its files,
  `prevent_destroy` or not. While the YAML is still there, run `databricks bundle deployment unbind <volume> -t <target>` as
  whoever deploys that target, then delete the YAML. A volume deleted by mistake comes back with `UNDROP VOLUME`, within 7
  days.
- **Exact lists:** a privilege you take off a list is revoked by the next run, and `[]` takes everything away. Groups
  that are not named are left alone.
- **Order:** the workflows deploy only this job (`bundle deploy --select`), run it, then deploy the rest.
- **Errors:** the file is checked before any SQL runs, and by the project's tests. The error names the place, for example
  `grants.prod.schemas names golden, which is not in schemas`. A failed catalog, schema or volume stops the job. A failed
  grant doesn't stop the other grants, but still fails the run. Known causes come with the fix.
- **It never drops anything**, and it runs on serverless compute, which catalogs in Default Storage need.
- **One-time access:** each deploy service principal needs `CREATE CATALOG` on the metastore, and the groups must
  exist at account level.

### Settings in your code

`src/config/settings.json` has one block per environment, filled in from `databricks.yml`:

```json
{
  "dev":  {"client_id_key": "client-id", "client_secret_key": "client-secret", "CATALOG_NAME": "sales_dev", "ENV": "dev", "SCOPE": "sales-dev"},
  "prod": {"client_id_key": "client-id", "client_secret_key": "client-secret", "CATALOG_NAME": "sales", "ENV": "prod", "SCOPE": "sales-prod"}
}
```

`Settings(spark)` gives you the block of the environment the code runs in. The code is the same in every project:

```python
from common import Settings

settings = Settings(spark)                       # or Settings(spark, env_override="prod")
settings.CATALOG_NAME, settings.SCOPE, settings.ENV
settings.CLIENT_ID, settings.CLIENT_SECRET       # read from the environment's secret scope
dbutils.secrets.get(settings.SCOPE, "api-key")
```

- **Your own values:** every key in a block becomes an attribute, so add a schema or a volume to each environment. Put
  names in it, never secret values.
- **Which environment:** the job parameter `env`, and dev when there is none, as in a notebook opened by hand. Notebooks
  need no widgets. The jobs dab-init writes pass `env: ${bundle.target}`; a job without it uses dev's values, in prod too.
- **Shared workspace:** dev and prod can live in the same one, because the workspace doesn't decide.

### GitHub sign-in

- **`secret`** (the default): each environment's deploy service principal signs in with an OAuth secret.
  - A workspace admin generates the secret; you store it as the environment secret `DATABRICKS_CLIENT_SECRET`.
  - It expires after 2 years at most.
- **`oidc`**: no stored secret. GitHub's short-lived tokens are trusted through a federation policy on each
  service principal, which only a Databricks account admin can create.

To switch later, run `dab-init add workflows --force` and give the other answer; `docs/CICD_SETUP.md` follows.

## What it never does

- Overwrite a file without `--force`, or delete one. Even `--force` only replaces the files it lists.
- Edit your `databricks.yml`: missing variables and targets are printed as YAML to paste.
- Push to GitHub or create a remote repository.
- Deploy, or change anything in a workspace. Only `--validate` talks to the dev workspace, and validate can
  create the bundle's dev folder there.
- Ask for or store a token, password or API key.

## Troubleshooting

- **"Sign in first: databricks auth login ..."**: the CLI has no credentials for the workspace. Run
  `databricks auth login --host <workspace-url>`, or pass `--profile <name>` for a profile you already have.
- **pip project: "Python 3.12 was not found"**: install Python 3.12 (`uv python install 3.12` works), then
  create the `.venv` as the message says.
- **A person's `databricks bundle deploy -t prod` fails on `service_principal_name`**: this is on purpose. Only
  the prod workflow deploys prod.
- **`uv sync` fails with "incompatible hardlinks" (os error 396)**: some Windows and OneDrive folders refuse
  hardlinks. `dab-init new` retries once with `uv sync --link-mode=copy`. If you see the error later, run that
  yourself or set `UV_LINK_MODE=copy`.
- **A step failed after the project was made**: the project is kept, and the message lists the commands to run
  by hand in the project folder.
- **Deploy fails on a model service: schema or secret not found**: create the schema and the secrets named in
  `resources/ai_gateway.yml` (Catalog Explorer) in every target's catalog.
- **Deploy fails on a Genie space: table not found**: the tables must exist in that target first. Run the job
  that builds them, or fix the names with `genie_sync.py` after tuning.

## Developing dab-init

```powershell
git clone https://github.com/1997vijay/dab-init
cd dab-init
uv run pytest -q                                 # needs the Databricks CLI on PATH
uv run python scripts/sync_templates.py          # after editing templates/common, job or workflows
uv build                                         # dist/dab_init-<version>-py3-none-any.whl
```

- The project template keeps copies of the common, job and workflows templates.
  `scripts/sync_templates.py --check`, which also runs as a test, fails when they differ.
- Set `DAB_INIT_YAML_SAMPLES` to a folder of bundle YAML templates to cross-check the built-in YAML reader
  against PyYAML.
- For a new version, raise `__version__` in `src/dab_init/__init__.py`.

## License

MIT. See [LICENSE](LICENSE).
