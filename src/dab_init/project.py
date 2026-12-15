"""Reading an existing project: its bundle, git root, package manager, Python package and house-rule gaps."""

from __future__ import annotations

import copy
import re
import subprocess
from pathlib import Path

from . import yamlish
from .steps import StepError, git

BUNDLE_FILES = ("databricks.yml", "databricks.yaml")
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
HOME_ROOT = "/Workspace/Users/${workspace.current_user.userName}/${bundle.name}/${bundle.target}"


def bundle_file(project: Path) -> Path | None:
    return next((Path(project) / name for name in BUNDLE_FILES if (Path(project) / name).is_file()), None)


def _load(path: Path) -> dict:
    try:
        data = yamlish.load(path.read_text(encoding="utf-8-sig"))
    except (yamlish.YamlError, UnicodeDecodeError) as exc:
        raise StepError(f"Could not read {path.name}: {exc}") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise StepError(f"{path.name} does not hold a bundle definition (expected 'key: value' lines at the top).")
    return data


def read_bundle(project: Path) -> dict:
    """databricks.yml of the project (a byte order mark is fine)."""
    path = bundle_file(project)
    if path is None:
        raise StepError(f"No databricks.yml in {project}. Run dab-init in the bundle's folder, or pass --project.")
    return _load(path)


def merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = value
    return out


def bundle_with_resources(project: Path) -> dict:
    """databricks.yml with the files its `include` patterns name (resources/*.yml) merged in."""
    project = Path(project)
    bundle = read_bundle(project)
    patterns = bundle.get("include") or []
    seen: set[Path] = set()
    for pattern in patterns if isinstance(patterns, list) else []:
        try:
            paths = sorted(project.glob(str(pattern)))
        except (ValueError, NotImplementedError):
            continue
        for path in paths:
            if path.is_file() and path not in seen:
                seen.add(path)
                bundle = merge(bundle, _load(path))
    return bundle


def git_root(path: Path, run=subprocess.run) -> Path | None:
    """The top folder of the git repository that holds path, or None."""
    try:
        proc = run([git(), "-C", str(path), "rev-parse", "--show-toplevel"], capture_output=True, text=True,
                   timeout=60)
    except OSError:
        return None
    top = (proc.stdout or "").strip()
    return Path(top) if proc.returncode == 0 and top else None


def package_manager(project: Path) -> str | None:
    """'uv', 'pip', or None when the project does not say."""
    project = Path(project)
    if (project / "uv.lock").is_file():
        return "uv"
    pyproject = project / "pyproject.toml"
    if pyproject.is_file():
        text = pyproject.read_text(encoding="utf-8-sig", errors="replace")
        if re.search(r"^\s*\[(dependency-groups|tool\.uv)(\]|\.)", text, re.M):
            return "uv"
    if any(project.glob("requirements*.txt")):
        return "pip"
    return None


def pyproject_name(pyproject: Path) -> str | None:
    if not pyproject.is_file():
        return None
    text = pyproject.read_text(encoding="utf-8-sig", errors="replace")
    try:
        import tomllib                                    # Python 3.11+
        name = tomllib.loads(text).get("project", {}).get("name")
        return name if isinstance(name, str) else None
    except ImportError:
        pass
    except Exception:                                     # not valid TOML: fall back to reading the line
        pass
    section = re.search(r"^\[project\]\s*$(.*?)(?=^\[|\Z)", text, re.M | re.S)
    m = section and re.search(r"""^\s*name\s*=\s*["']([^"']+)["']""", section.group(1), re.M)
    return m.group(1) if m else None


def package_names(project: Path) -> list[str]:
    """The project's Python packages under src/: the pyproject name if that folder exists, else every package.

    Folder names are compared exactly, capitals included: Windows and macOS also say src/consumerreviews exists
    when the folder is src/ConsumerReviews, and `import consumerreviews` would not find that folder.
    """
    project = Path(project)
    src = project / "src"
    folders = sorted(d.name for d in src.iterdir() if d.is_dir()) if src.is_dir() else []
    name = pyproject_name(project / "pyproject.toml")
    if name:
        normalised = re.sub(r"[-.]+", "_", name).lower()
        if normalised in folders:
            return [normalised]
    return [f for f in folders if (src / f / "__init__.py").is_file()]


def node_type_for(host: str) -> str:
    """A general-purpose node type for classic compute on the workspace's cloud."""
    if "azuredatabricks.net" in host:
        return "Standard_D4ds_v5"
    if "gcp.databricks.com" in host:
        return "n2-highmem-4"
    return "i3.xlarge"


def missing_variables(bundle: dict, names: list[str]) -> list[str]:
    variables = bundle.get("variables") or {}
    return [name for name in names if name not in variables]


def house_rule_findings(bundle: dict) -> list[str]:
    """Where the production target breaks the team's rules, each with the YAML to paste."""
    targets = bundle.get("targets") or {}
    prod = [(name, t or {}) for name, t in targets.items() if isinstance(t, dict) and t.get("mode") == "production"]
    if not prod and isinstance(targets.get("prod"), dict):
        prod = [("prod", targets["prod"])]
    top_workspace = bundle.get("workspace") or {}
    findings = []
    for name, target in prod:
        root = (target.get("workspace") or {}).get("root_path") or top_workspace.get("root_path")
        person = re.match(r"(/Workspace)?/Users/([^/$]+)/", root or "")
        if (root is None or re.match(r"(/Workspace)?/Shared(/|$)", root)
                or (person and not _UUID.fullmatch(person.group(2)))):
            where = {None: "is not set"}.get(root, f"is {root}")
            findings.append(
                f"Target '{name}': root_path {where}. Deploy prod into the folder of whoever deploys it (the deploy "
                f"service principal in GitHub Actions), which nobody else can change. Under targets.{name}:\n"
                f"    workspace:\n      root_path: {HOME_ROOT}")
        permissions = target.get("permissions") or bundle.get("permissions") or []
        if permissions and all(isinstance(p, dict) and "user_name" in p for p in permissions):
            findings.append(
                f"Target '{name}': only people have permissions, so nobody else can manage prod when they leave. "
                f"Under targets.{name}:\n"
                "    permissions:\n      - group_name: data-engineers   # your team's workspace group\n"
                "        level: CAN_VIEW\n"
                "      - service_principal_name: ${workspace.current_user.userName}   # the SP GitHub Actions deploys as\n"
                "        level: CAN_MANAGE")
    return findings
