"""SAAS_MOTION_ENABLED (saas.jobs.service.motion_enabled): off by default, "Prompt to video" is neither offered nor
sold anywhere (the new-job page, API v1, MCP, /pricing, the catalog, the docs), its routes answer like an unknown
route, and a motion job made before still shows. On, every surface has it (the flow itself: test_motion_product.py)."""
from __future__ import annotations

import pytest

from core_fixtures import core, login, make_key, make_user  # noqa: F401
from render_fixtures import gha  # noqa: F401
from test_mcp_server import rpc
from test_motion_product import OPTS

MOTION_TOOLS = {"create_motion_video", "get_motion_script", "update_motion_script", "render_motion_video"}


@pytest.fixture()
def motion_on(monkeypatch):
    from saas.config import settings

    monkeypatch.setattr(settings, "motion_enabled", True)


def _surfaces(client, saas_db, email):
    """What each surface shows of "Prompt to video", for one studio user with an API key."""
    from saas.web import content

    u = make_user(saas_db, email, plan="studio", credits=50)
    key = make_key(saas_db, u)
    rpc(client, key, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "pytest", "version": "1"}})
    docs = content.docs_context()
    return {"new": "Prompt to video" in client.get("/app/new", headers=login(client, email)).text,
            "tools": MOTION_TOOLS & {t["name"] for t in rpc(client, key, "tools/list").json()["result"]["tools"]},
            "pricing": "Prompt to video" in client.get("/pricing").text,
            "catalog": client.get("/api/billing/catalog").json()["motion"] is not None,
            "docs": [e[1] for e in docs["endpoints"] if e[2].startswith("Prompt to video")]
            + [t[0] for t in docs["tools"] if "motion" in t[0]]
            + (["writing"] if "writing" in docs["flow"] else [])
            + [o["name"] for o in docs["options"] if "motion" in o["what"]]}


def test_off_by_default_nothing_offers_or_sells_it(client, core, saas_db, gha):
    from saas.config import settings

    assert settings.motion_enabled is False
    assert _surfaces(client, saas_db, "off@example.com") == {"new": False, "tools": set(), "pricing": False,
                                                             "catalog": False, "docs": []}
    page = client.get("/app/new", headers=login(client, "off@example.com")).text
    assert 'value="shorts"' in page and 'value="highlights"' in page and 'value="motion"' not in page


def test_on_every_surface_has_it(motion_on, client, core, saas_db, gha):
    s = _surfaces(client, saas_db, "on@example.com")
    assert s["new"] and s["tools"] == MOTION_TOOLS and s["pricing"] and s["catalog"]
    assert len(s["docs"]) == 5 + 4 + 1 + 1  # 5 routes, 4 tools, the writing stage, the output option


def test_off_its_routes_answer_like_an_unknown_route(client, core, saas_db, gha):
    u = make_user(saas_db, "v1-off@example.com", plan="studio", credits=50)
    key = {"Authorization": f"Bearer {make_key(saas_db, u)}"}
    assert client.post("/api/v1/no-such-route", headers=key).status_code == 404
    calls = [("post", "/api/v1/jobs", {"options": OPTS}), ("post", "/api/v1/estimate", {"output": "motion"}),
             ("get", "/api/v1/jobs/job_x/script", None), ("put", "/api/v1/jobs/job_x/script", {"beats": [{}]}),
             ("post", "/api/v1/jobs/job_x/script/rewrite", {"beat": "b1"}),
             ("post", "/api/v1/jobs/job_x/confirm", {}), ("post", "/api/v1/jobs/job_x/remake", None)]
    for method, path, body in calls:
        r = client.request(method, path, json=body, headers=key)
        assert (r.status_code, r.json()) == (404, {"error": "not_found", "message": "Not found."}), path
    h = login(client, "v1-off@example.com")
    assert client.post("/api/jobs", json={"options": OPTS}, headers=h).status_code == 404
    assert client.post("/api/jobs/estimate", json={"output": "motion"}, headers=h).status_code == 404


def test_a_motion_job_made_before_still_shows(client, core, saas_db, gha, monkeypatch):
    from saas.config import settings

    make_user(saas_db, "before@example.com", plan="studio", credits=50)
    h = login(client, "before@example.com")
    monkeypatch.setattr(settings, "motion_enabled", True)
    jid = client.post("/api/jobs", json={"options": OPTS}, headers=h).json()["id"]
    monkeypatch.setattr(settings, "motion_enabled", False)
    job = client.get(f"/api/jobs/{jid}", headers=h)
    assert job.status_code == 200 and job.json()["output"] == "motion"
    page = client.get(f"/app/jobs/{jid}", headers=h)
    assert page.status_code == 200 and "data-motion-remake" not in page.text
    assert client.post(f"/api/jobs/{jid}/remake", headers=h).status_code == 404  # a remake is a new motion job
