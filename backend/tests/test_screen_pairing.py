"""Pairing acceptance tests. Only against conftest's disposable PostgreSQL instance."""
import uuid
from unittest.mock import AsyncMock

import pytest_asyncio
from sqlalchemy import select, text

from app.api.v1.endpoints import pairing
from app.models.media import CmsMedia
from app.models.organization import CmsOrganization, CmsSite
from app.models.player import CmsPlayer
from app.models.playlist import CmsPlaylist, CmsPlaylistItem
from app.models.schedule import CmsSchedule, CmsScheduleRule, CmsScheduleTarget
from tests.test_provisioning import admin_token, org, org_admin  # noqa: F401

BASE = "/api/v1/pairing"


@pytest_asyncio.fixture
async def setup_pair(client, db_session, admin_token, org, monkeypatch):
    # Unit of isolation: no shared Redis counter across local test runs.
    monkeypatch.setattr(pairing, "_limit", AsyncMock())
    auth = {"Authorization": f"Bearer {admin_token}"}
    media = CmsMedia(id_org=org.id_org, media_name="Screen.png", media_type="image",
                     storage_key=uuid.uuid4().hex, checksum_sha256=uuid.uuid4().hex * 2)
    site = CmsSite(id_org=org.id_org, site_name="Accueil")
    playlist = CmsPlaylist(id_org=org.id_org, playlist_name="Publié")
    empty = CmsPlaylist(id_org=org.id_org, playlist_name="Vide")
    db_session.add_all([site, media, playlist, empty])
    await db_session.flush()
    db_session.add(CmsPlaylistItem(id_playlist=playlist.id_playlist, id_media=media.id_media))
    await db_session.commit()
    start = await client.post(BASE + "/start", json={"platform": "chromeos"})
    assert start.status_code == 201 and start.headers["cache-control"] == "no-store"
    s = start.json()
    assert len(s["code"]) == 6 and s["code"].isdigit() and s["expires_in"] == 300
    claim = {"code": s["code"], "player_name": " Buvette   01 ",
             "id_playlist": playlist.id_playlist, "id_site": site.id_site}
    return auth, claim, {"device_secret": s["device_secret"]}, empty.id_playlist


async def test_one_screen_one_schedule(client, db_session, setup_pair):
    auth, claim, proof, empty_id = setup_pair
    options = await client.get(BASE + "/options", headers=auth)
    assert options.status_code == 200
    assert [p["id_playlist"] for p in options.json()["playlists"]] == [claim["id_playlist"]]
    assert (await client.post(BASE + "/poll", json=proof)).json() == {"status": "pending"}
    result = await client.post(BASE + "/claim", headers=auth, json=claim)
    assert result.status_code == 201
    assert set(result.json()) == {"id_player", "id_schedule", "platform"}
    pid = result.json()["id_player"]
    sid = result.json()["id_schedule"]
    assert (await db_session.get(CmsPlayer, pid)).player_name == "Buvette 01"
    assert (await db_session.get(CmsSchedule, sid)).id_playlist == claim["id_playlist"]
    target = await db_session.scalar(select(CmsScheduleTarget).filter_by(id_schedule=sid))
    assert target.target_type == "player" and target.target_id == pid
    assert await db_session.scalar(select(CmsScheduleRule.rule_type).filter_by(id_schedule=sid)) == "always"
    assert (await client.post(BASE + "/claim", headers=auth, json=claim)).status_code == 409
    repeat = dict(claim, player_name="Buvette 02")
    assert (await client.post(BASE + "/claim", headers=auth, json=repeat)).status_code == 410
    wrong = {"device_secret": "x" * 43}
    assert (await client.post(BASE + "/poll", json=wrong)).status_code == 410
    result = await client.post(BASE + "/poll", json=proof)
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    assert result.json()["id_player"] == pid and result.json()["player_token"]
    assert (await client.post(BASE + "/poll", json=proof)).status_code == 410


async def test_reject_invalid_claims_without_consuming(client, db_session, setup_pair):
    auth, claim, proof, empty_id = setup_pair
    foreign = CmsOrganization(org_slug="other-" + uuid.uuid4().hex[:8], org_name="Other")
    db_session.add(foreign)
    await db_session.flush()
    foreign_site = CmsSite(id_org=foreign.id_org, site_name="Other")
    foreign_list = CmsPlaylist(id_org=foreign.id_org, playlist_name="Other")
    db_session.add_all([foreign_site, foreign_list])
    await db_session.commit()
    assert (await client.post(BASE + "/claim", json=claim)).status_code in (401, 403)
    for change, expected in [
        ({"player_name": "   "}, 422), ({"code": "12345"}, 422),
        ({"id_org": foreign.id_org}, 422), ({"id_playlist": empty_id}, 422),
        ({"id_site": foreign_site.id_site}, 404), ({"id_playlist": foreign_list.id_playlist}, 404),
    ]:
        response = await client.post(BASE + "/claim", headers=auth, json={**claim, **change})
        assert response.status_code == expected
    assert (await client.post(BASE + "/poll", json=proof)).json() == {"status": "pending"}
    assert (await client.post(BASE + "/claim", headers=auth, json=claim)).status_code == 201


async def test_expiry(client, db_session, setup_pair):
    auth, claim, proof, _ = setup_pair
    await db_session.execute(text("""
        UPDATE cms_screen_pairings SET expires_at = now() - interval '1 minute'
        WHERE code_hash = :key
    """), {"key": pairing.digest("code", claim["code"])})
    await db_session.commit()
    assert (await client.post(BASE + "/claim", headers=auth, json=claim)).status_code == 410
    assert (await client.post(BASE + "/poll", json=proof)).status_code == 410


async def test_lost_response(client, db_session, setup_pair):
    auth, claim, proof, _ = setup_pair
    proof["delivery_id"] = uuid.uuid4().hex
    assert (await client.post(BASE + "/claim", headers=auth, json=claim)).status_code == 201
    first = await client.post(BASE + "/poll", json=proof)
    assert first.status_code == 200
    mismatch = dict(proof, delivery_id=uuid.uuid4().hex)
    assert (await client.post(BASE + "/poll", json=mismatch)).status_code == 410
    again = await client.post(BASE + "/poll", json=proof)
    assert again.status_code == 200 and again.json() == first.json()
    player = await db_session.get(CmsPlayer, first.json()["id_player"])
    token = player.player_token
    player.player_token = "rotated"
    await db_session.commit()
    assert (await client.post(BASE + "/poll", json=proof)).status_code == 410
    player.player_token = token
    player.status = "online"
    await db_session.commit()
    assert (await client.post(BASE + "/poll", json=proof)).status_code == 410
    player.status = "offline"
    await db_session.execute(text("""
        UPDATE cms_screen_pairings SET expires_at = clock_timestamp() - interval '1 second'
        WHERE code_hash = :key
    """), {"key": pairing.digest("code", claim["code"])})
    await db_session.commit()
    assert (await client.post(BASE + "/poll", json=proof)).status_code == 410


async def test_empty_tenant_context(db_session, setup_pair, org):
    await db_session.execute(text("SET LOCAL ROLE signflow_app"))
    await db_session.execute(text("SELECT set_config('app.current_org_id', :org, true)"),
                             {"org": str(org.id_org)})
    assert await db_session.scalar(text("SELECT count(*) FROM cms_playlists")) == 2
    await db_session.execute(text("SELECT set_config('app.current_org_id', '', true)"))
    assert await db_session.scalar(text("SELECT count(*) FROM cms_playlists")) == 0
