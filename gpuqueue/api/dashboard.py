"""Serving the web dashboard.

The files are public: they contain no data, and the page asks the API for that with a key. They are
built from ``frontend/``.
"""

from pathlib import Path
from typing import Any, Final

from fastapi import FastAPI, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

_FILES: Final = Path(__file__).parent.parent / "dashboard"

# The page holds the API key, so nothing from elsewhere may run in it, frame it, or be sent to.
_HEADERS: Final = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; "
        "img-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; "
        "frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


class _Assets(StaticFiles):
    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers.update(_HEADERS)
        # Their names contain a hash of their content.
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


def install_dashboard(app: FastAPI) -> None:
    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        # Always checked for changes, because it names the current files.
        return FileResponse(_FILES / "index.html", headers=_HEADERS | {"Cache-Control": "no-cache"})

    app.mount("/assets", _Assets(directory=_FILES / "assets"), name="assets")
