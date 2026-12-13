"""Local, read-only author workspace served by agws dashboard."""

import json
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode

from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ..llm.usage import combined
from . import summary, views
from .artifacts import visible_artifact
from .evaluations import evaluation_view
from .loaders import BundleError, load_world
from .usage import generation_reports

ASSETS = Path(__file__).parent
NAV = {
    "worlds": "Worlds",
    "plans": "Task plans",
    "scenarios": "Scenarios",
    "evaluations": "Evaluations",
    "activity": "Activity",
    "compare": "Compare worlds",
    "files": "Artifacts",
}


def create_app(
    root: Path, *, published: bool = False, reviewer: bool | None = None
) -> Starlette:
    root = root.resolve()
    if reviewer is None:
        reviewer = not published
    nav = NAV
    companies = {}
    bundle_sources = result_sources = artifact_sources = None
    if published:
        from ..publication.catalog import Catalog

        nav = {
            key: NAV[key]
            for key in ("worlds", "plans", "scenarios", "evaluations", "files")
        }
        catalog = Catalog.load(root)
        companies = {c.id: c.name for c in catalog.companies}
        bundle_sources = tuple(c.bundle(root) for c in catalog.companies)
        result_sources = (root / "results",)
        artifact_sources = (*bundle_sources, *result_sources)
    templates = Environment(
        loader=FileSystemLoader(ASSETS / "templates"),
        autoescape=select_autoescape(["html"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    templates.filters["pretty"] = lambda value: json.dumps(
        value.model_dump(mode="json") if hasattr(value, "model_dump") else value,
        ensure_ascii=False,
        indent=2,
    )
    templates.globals.update(
        display_name=summary.display_name,
        run_label=summary.run_label,
        run_progress=summary.run_progress,
        artifact_rows=summary.artifact_rows,
        stage_steps=summary.stage_steps,
        duration=summary.format_duration,
        elapsed=summary.elapsed,
        nav=nav,
        brand="Business Evals" if published else "Agent World Studio",
        published=published,
        reviewer=reviewer,
    )

    def dashboard(request: Request) -> HTMLResponse:
        home = request.url.path == "/" and not request.query_params
        page = request.path_params.get("page", "evaluations" if home else "worlds")
        if page not in nav:
            raise HTTPException(404)
        query = dict(request.query_params)

        def link(dest: str | None = None, **updates: object) -> str:
            target = dest or page
            if not dest:
                params = query.copy()
            elif target in ("worlds", "plans", "scenarios"):
                params = {
                    k: v for k, v in query.items() if k in ("world", "q", "validation")
                }
            else:
                params = {}
            params.update(updates)
            encoded = urlencode(
                {k: v for k, v in params.items() if v is not None and v != ""}
            )
            return f"/{target}" + ("?" + encoded if encoded else "")

        data = dict(
            root=root,
            page=page,
            title=NAV[page],
            query=query,
            link=link,
            now=datetime.now(UTC),
            template=page + ".html",
            world=None,
        )
        try:
            if not root.is_dir():
                raise BundleError(f"Workspace directory is unavailable: {root}")
            if page in ("worlds", "plans", "scenarios") and (
                name := query.get("world")
            ):
                path = views.selected_world(root, name, sources=bundle_sources)
                try:
                    world = load_world(path)
                except (BundleError, OSError) as error:
                    if page != "worlds":
                        raise
                    data.update(
                        template="unreadable.html",
                        title=path.name,
                        problem=str(error),
                        **views.files_view(root, query, scope=path),
                    )
                else:
                    data.update(world=world)
                    if page == "worlds":
                        data.update(
                            title=summary.display_name(world),
                            template="world.html",
                            **views.world_view(
                                root, path, world, query, sources=bundle_sources
                            ),
                        )
            if page == "worlds" and not query.get("world"):
                data.update(views.registry(root, query, sources=bundle_sources))
            elif page in ("plans", "scenarios"):
                data.update(
                    views.stage_view(
                        root, query, page, data["world"], sources=bundle_sources
                    )
                )
            elif page == "evaluations" and not (
                query.get("file") or query.get("artifacts")
            ):
                if not reviewer and "evidence" in query:
                    raise HTTPException(404)
                data.update(
                    evaluation_view(
                        root,
                        query,
                        companies=companies,
                        reviewer=reviewer,
                        result_sources=result_sources,
                        bundle_sources=bundle_sources,
                    )
                )
                if home and not data["runs"]:
                    page = "worlds"
                    data.update(
                        page=page,
                        title=NAV[page],
                        template="worlds.html",
                        **views.registry(root, query, sources=bundle_sources),
                    )
            elif page in ("files", "evaluations"):
                data.update(
                    template="files.html",
                    **views.files_view(
                        root,
                        query,
                        evaluations=page == "evaluations",
                        sources=result_sources
                        if page == "evaluations"
                        else artifact_sources,
                    ),
                )
            elif page == "activity":
                data.update(views.activity(root, query))
            elif page == "compare":
                data.update(views.compare(root, query))
            if not published and (
                page == "activity"
                or (page == "evaluations" and data.get("tab") == "overview")
            ):
                reports = generation_reports(root)
                data.update(
                    generation=reports,
                    generation_total=combined(
                        r.total if r else None for r in reports.values()
                    ),
                )
        except (BundleError, OSError) as error:
            data.update(template="problem.html", problem=str(error))
        partial = (
            request.headers.get("HX-Request") == "true"
            and request.headers.get("HX-History-Restore-Request") != "true"
        )
        view = "frame.html" if partial else "base.html"
        if (
            partial
            and request.headers.get("HX-Target") == "inspection"
            and page == "scenarios"
            and data["template"] == "scenarios.html"
            and data.get("scenario")
        ):
            view = "inspection.html"
        response = HTMLResponse(
            templates.get_template(view).render(partial=partial, **data),
            headers={
                "Vary": "HX-Request, HX-Target, HX-History-Restore-Request",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
        if (
            partial
            and request.headers.get("HX-Target") == "inspection"
            and view != "inspection.html"
        ):
            response.headers["HX-Retarget"] = "#workspace"
            response.headers["HX-Reswap"] = "outerHTML"
        return response

    def download(request: Request) -> FileResponse:
        name = request.query_params.get("file")
        file = visible_artifact(root, name or "")
        if file is None or (
            artifact_sources is not None
            and not any(file.resolve().is_relative_to(p) for p in artifact_sources)
        ):
            raise HTTPException(404)
        return FileResponse(
            file,
            filename=file.name,
            media_type="application/octet-stream",
            headers={"X-Content-Type-Options": "nosniff"},
        )

    return Starlette(
        routes=[
            Mount("/static", app=StaticFiles(directory=ASSETS / "static")),
            Route("/download", download),
            Route("/", dashboard),
            Route("/{page}", dashboard),
        ]
    )
