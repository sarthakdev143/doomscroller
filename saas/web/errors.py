"""HTML 404 and 500 pages for browsers; machine paths keep their JSON.

The integrator calls install(app) from saas.main.create_app. Only status 404 and 500 are handled, so
every other agent's 401/403/409/429 responses pass through untouched, and on API-style paths even a
404 is answered by FastAPI's own handler, exactly as before.
"""
from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..templating import templates

log = logging.getLogger("saas.web")

_MACHINE_PREFIXES = ("/api", "/auth/", "/admin", "/webhooks", "/mcp", "/files/", "/static/", "/ts/",
                     "/admin-static/", "/_")


def _wants_html(request: Request) -> bool:
    path = request.url.path
    if path.startswith(_MACHINE_PREFIXES):
        return False
    accept = request.headers.get("accept", "").strip()
    if not accept:
        return True  # a browser page load or a client with no preference
    types = []
    for part in accept.split(","):
        bits = [b.strip().lower() for b in part.split(";")]
        q = next((b.split("=", 1)[1] for b in bits[1:] if b.startswith("q=")), "1")
        try:
            if float(q) <= 0:
                continue  # an explicitly rejected type (text/html;q=0) is not wanted
        except ValueError:
            pass
        if bits[0]:
            types.append(bits[0])
    # `*/*` alone (curl, TestClient, a plain page fetch) is not a request for JSON: a page path gets the HTML 404 (#125).
    return "text/html" in types or "application/xhtml+xml" in types or types == ["*/*"]


def _page(request: Request, template: str, status_code: int):
    from .routes import _base_context  # late: routes imports the db layer

    return templates.TemplateResponse(request, template, _base_context(request), status_code=status_code)


async def not_found(request: Request, exc: StarletteHTTPException):
    if not _wants_html(request):
        return await http_exception_handler(request, exc)
    return _page(request, "errors/404.html", 404)


async def server_error(request: Request, exc: Exception):
    from ..security.middleware import stamp_security_headers  # 500s bypass SecurityMiddleware's send_wrapper

    log.exception("unhandled error on %s %s", request.method, request.url.path, exc_info=exc)
    if not _wants_html(request):
        resp = JSONResponse({"error": "server_error", "message": "Something went wrong on our side."},
                            status_code=500)
    else:
        try:
            resp = _page(request, "errors/500.html", 500)
        except Exception:  # the page itself failed to render: fall back to text, never a second traceback
            resp = JSONResponse({"error": "server_error", "message": "Something went wrong on our side."},
                                status_code=500)
    stamp_security_headers(request, resp)
    return resp


def install(app: FastAPI) -> None:
    app.add_exception_handler(404, not_found)
    app.add_exception_handler(500, server_error)
