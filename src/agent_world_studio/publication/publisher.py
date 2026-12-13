"""Assemble a locked, installable evaluation collection from validated bundles."""

import json
import os
import shutil
import subprocess
import tomllib
from pathlib import Path
from tempfile import TemporaryDirectory

from ..artifacts import write_json
from ..config import Backend
from ..runtime.bundle import load_bundle
from .catalog import Catalog, Company

_PACKAGE = Path(__file__).resolve().parents[1]


def _assets() -> Path:
    installed = Path(__file__).with_name("assets")
    return installed if installed.is_dir() else _PACKAGE.parents[1]


def _write_project(path: Path, fields: dict) -> None:
    import tomli_w

    path.write_text(tomli_w.dumps(fields), encoding="utf-8")


def _runtime(root: Path, catalog: Catalog, providers: set[str]) -> None:
    assets = _assets()
    studio = tomllib.loads((assets / "pyproject.toml").read_text())
    project = studio["project"]
    optional = project["optional-dependencies"]
    extras = {"runtime", "dashboard", *providers}
    if "inspect-ai" in catalog.backends:
        extras.add("inspect")
    dependencies = [*project["dependencies"], "httpx>=0.28,<1"]
    for extra in sorted(extras):
        dependencies.extend(optional[extra])
    # Install Studio locally so workers and native CLIs import the very same sources.
    runtime = root / "runtime"
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", "assets")
    shutil.copytree(_PACKAGE, runtime / "src/agent_world_studio", ignore=ignore)
    shutil.copyfile(assets / "LICENSE", runtime / "LICENSE")
    _write_project(
        runtime / "pyproject.toml",
        {
            "build-system": studio["build-system"],
            "project": {
                "name": project["name"],
                "version": project["version"],
                "license": project["license"],
                "requires-python": project["requires-python"],
                "dependencies": list(dict.fromkeys(dependencies)),
            },
            "tool": {"hatch": {"metadata": {"allow-direct-references": True}}},
        },
    )
    members = ["runtime"]
    packages = ["agent-world-studio"]
    if "verifiers-v1" in catalog.backends:
        taskset = "agent_world_studio_taskset"
        adapter = root / "environments" / taskset
        _copy_project(assets, studio, taskset, adapter)
        spec = tomllib.loads((adapter / "pyproject.toml").read_text())
        spec["project"].pop("readme", None)
        # The workspace runtime already installs the simulators selected by the bundles.
        spec["project"]["dependencies"] = [
            "agent-world-studio" if dep.startswith("agent-world-studio[") else dep
            for dep in spec["project"]["dependencies"]
        ]
        _write_project(adapter / "pyproject.toml", spec)
        packages.append(spec["project"]["name"])
        members.append("environments/" + taskset)
    if "inspect-ai" in catalog.backends:
        shutil.copyfile(
            _PACKAGE / "evaluation/inspect_tasks.py", root / "inspect_tasks.py"
        )
    if "halo" in catalog.backends:
        _copy_project(assets, studio, "agent_world_studio_halo", root / "halo")
    _write_project(
        root / "pyproject.toml",
        {
            "project": {
                "name": "studio-evaluations",
                "version": "1.0.0",
                "requires-python": ">=3.13,<3.14",
                "dependencies": packages,
            },
            "tool": {
                "uv": {
                    "package": False,
                    "workspace": {"members": members},
                    "sources": {name: {"workspace": True} for name in packages},
                }
            },
        },
    )
    (root / ".python-version").write_text("3.13\n")
    # Prefer the same resolved package versions as the author runtime.
    shutil.copyfile(assets / "uv.lock", root / "uv.lock")
    try:
        subprocess.run(
            ["uv", "lock", "--python", "3.13", "--no-python-downloads"],
            cwd=root,
            check=True,
        )
    except subprocess.CalledProcessError as error:
        raise ValueError(
            f"uv could not lock the published dependencies (exit {error.returncode})"
        ) from error


def _copy_project(assets: Path, studio: dict, name: str, target: Path) -> None:
    # Use the same distribution inventory in a source checkout and an installed wheel.
    prefix = Path("environments") / name
    files = studio["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    target.mkdir(parents=True)
    for item in map(Path, files):
        if not item.is_relative_to(prefix) or item.name == "README.md":
            continue
        path = assets / item
        dest = target / item.relative_to(prefix)
        if path.is_dir():
            shutil.copytree(
                path,
                dest,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"),
            )
        else:
            shutil.copyfile(path, dest)


def _entry(company: Company | None = None) -> str:
    location = "Path(__file__).resolve()"
    args = location + ".parent"
    if company:
        args = f"{location}.parents[2], company_id={company.id!r}"
    return (
        "from pathlib import Path\n\n"
        "from agent_world_studio.publication.launcher import main\n\n\n"
        f'if __name__ == "__main__":\n    main({args})\n'
    )


def _replay(root: Path) -> None:
    # Keep the installed environment outside the repository, even with git add -f.
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env["UV_PROJECT_ENVIRONMENT"] = str(root.parent / "replay-environment")
    try:
        subprocess.run(
            [
                "uv",
                "run",
                "--locked",
                "--python",
                "3.13",
                "--no-python-downloads",
                "python",
                "-I",
                "-B",
                "-m",
                "agent_world_studio.publication.replay",
            ],
            cwd=root,
            env=env,
            check=True,
        )
    except subprocess.CalledProcessError as error:
        raise ValueError(
            f"Packaged runtime replay failed (exit {error.returncode})"
        ) from error


def _commit_collection(root: Path) -> None:
    """Make the new publication directly cloneable, including all manifest assets."""
    try:
        subprocess.run(
            ["git", "init", "--quiet", "--initial-branch=main"], cwd=root, check=True
        )
        subprocess.run(["git", "add", "--force", "."], cwd=root, check=True)
        subprocess.run(
            [
                "git",
                "-c",
                "user.name=Agent World Studio",
                "-c",
                "user.email=publisher@agent-world-studio.invalid",
                "commit",
                "--quiet",
                "--no-gpg-sign",
                "-m",
                "Publish evaluation collection",
            ],
            cwd=root,
            check=True,
        )
    except subprocess.CalledProcessError as error:
        raise ValueError(
            f"Git could not create the publication commit (exit {error.returncode})"
        ) from error


def publish(bundles: list[Path], destination: Path, *, backends: list[Backend]) -> Path:
    """Verify, package and replay all inputs before exposing the repository."""
    destination = destination.absolute()
    sources = [path.resolve() for path in bundles]
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"Publication destination already exists: {destination}")
    if any(
        destination.resolve().is_relative_to(path)
        for path in [*sources, _PACKAGE, _assets() / "environments"]
    ):
        raise ValueError("Publish outside the input bundles and runtime sources")
    companies = []
    providers = set()
    for path in sources:
        bundle = load_bundle(path)
        companies.append(
            Company(
                id=bundle.world.company.company_id,
                name=bundle.world.company.name,
                bundle_revision=bundle.manifest.bundle_revision,
            )
        )
        providers.update(bundle.manifest.provider_versions)
    catalog = Catalog(companies=companies, backends=backends)
    destination.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=destination.parent, prefix=".publishing-") as temp:
        root = Path(temp) / "collection"
        root.mkdir()
        for company, source in zip(companies, sources, strict=True):
            target = company.bundle(root)
            shutil.copytree(source, target)
            load_bundle(target, expected_revision=company.bundle_revision)
            (target.parent / "eval.py").write_text(_entry(company))
        write_json(root / "catalog.json", catalog)
        (root / "eval.py").write_text(_entry())
        (root / ".gitignore").write_text(
            ".venv/\n__pycache__/\nresults/*\n!results/.gitkeep\n.env\n"
        )
        (root / "results").mkdir()
        (root / "results/.gitkeep").touch()
        (root / ".gitattributes").write_text("companies/*/bundle/** -text\n")
        _runtime(root, catalog, providers)
        _replay(root)
        (root / "README.md").write_text(_readme(root, catalog), encoding="utf-8")
        _commit_collection(root)
        root.rename(destination)
    return destination


def _readme(root: Path, catalog: Catalog) -> str:
    from jinja2 import Environment, FileSystemLoader, StrictUndefined

    template = Environment(
        loader=FileSystemLoader(Path(__file__).parent),
        undefined=StrictUndefined,
        keep_trailing_newline=True,
        trim_blocks=True,
        lstrip_blocks=True,
    ).get_template("README.md.jinja2")
    first = catalog.companies[0]
    manifest = json.loads((first.bundle(root) / "manifest.json").read_bytes())
    return template.render(
        catalog=catalog, company=first, task=manifest["scenario_ids"][0]
    )
