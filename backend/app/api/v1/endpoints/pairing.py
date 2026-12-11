"""Pair a new screen with a published playlist without typing a JWT on a TV."""

import hmac
import secrets
from typing import Annotated, Literal

import redis.asyncio as redis
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from redis.exceptions import RedisError
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.endpoints.schedules import _audit, _validate_playlist_choice
from app.core.config import settings
from app.core.deps import get_db, get_db_worker, require_org_admin, require_permission
from app.core.security import create_player_token
from app.models.audit_log import CmsAuditLog
from app.models.organization import CmsSite
from app.models.player import CmsPlayer
from app.models.playlist import CmsPlaylist, CmsPlaylistItem
from app.models.schedule import CmsSchedule, CmsScheduleRule, CmsScheduleTarget
from app.models.user import CmsUser

router = APIRouter(prefix="/pairing", tags=["pairing"])
Admin = Annotated[CmsUser, Depends(require_org_admin)]
Tenant = Annotated[AsyncSession, Depends(get_db)]
Devices = Annotated[AsyncSession, Depends(get_db_worker)]
TTL = 300
rights = [Depends(require_permission("schedules", "create")),
          Depends(require_permission("playlists", "read"))]


class Start(BaseModel):
    platform: Literal["android", "chromeos"]


class Poll(BaseModel):
    device_secret: SecretStr = Field(min_length=43, max_length=43)
    delivery_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(pattern=r"^[0-9]{6}$")
    player_name: str = Field(min_length=1, max_length=120)
    id_playlist: int = Field(gt=0)
    id_site: int | None = Field(default=None, gt=0)

    @field_validator("player_name")
    @classmethod
    def clean_name(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("Nom obligatoire")
        return value


def digest(kind: str, value: str) -> str:
    return hmac.digest(settings.CMS_JWT_SECRET.encode(),
                       f"adidom-pair-v1/{kind}/{value}".encode(), "sha256").hex()


async def _limit(key: str, maximum: int) -> None:
    # Pairing stops on limiter failure. Redis never sees a code or a device credential.
    name = "adidom:pair:" + digest("limit", key)
    try:
        async with redis.from_url(settings.REDIS_URL, socket_connect_timeout=2,
                                  socket_timeout=2) as client:
            async with client.pipeline(transaction=True) as batch:
                batch.incr(name).expire(name, 60, nx=True)
                count, _ = await batch.execute()
    except (RedisError, OSError) as exc:
        raise HTTPException(503, "Association temporairement indisponible") from exc
    if count > maximum:
        raise HTTPException(429, "Réessayez dans une minute", headers={"Retry-After": "60"})


@router.post("/start", status_code=201)
async def start(body: Start, request: Request, response: Response, db: Devices):
    response.headers["Cache-Control"] = "no-store"
    await _limit("start:" + (request.client.host if request.client else "unknown"), 40)
    await _limit("global", 150)
    await db.execute(text("DELETE FROM cms_screen_pairings WHERE expires_at <= now()"))
    for _ in range(8):
        code = f"{secrets.randbelow(1_000_000):06d}"
        secret = secrets.token_urlsafe(32)
        inserted = await db.scalar(text("""
            INSERT INTO cms_screen_pairings (code_hash,device_hash,platform,expires_at)
            VALUES (:code,:device,:platform,now() + make_interval(secs => :ttl))
            ON CONFLICT DO NOTHING RETURNING 1
        """), {"code": digest("code", code), "device": digest("device", secret),
               "platform": body.platform, "ttl": TTL})
        if inserted:
            await db.commit()
            return {"code": code, "device_secret": secret, "expires_in": TTL}
    raise HTTPException(503, "Réessayez dans un instant")


def published():
    return select(CmsPlaylistItem.id_item).where(
        CmsPlaylistItem.id_playlist == CmsPlaylist.id_playlist
    ).exists()


@router.get("/options", dependencies=rights)
async def options(user: Admin, db: Tenant):
    playlists = await db.execute(select(CmsPlaylist.id_playlist, CmsPlaylist.playlist_name)
        .where(CmsPlaylist.id_org == user.id_org, CmsPlaylist.is_deleted.is_(False), published())
        .order_by(CmsPlaylist.playlist_name))
    sites = await db.execute(select(CmsSite.id_site, CmsSite.site_name)
        .where(CmsSite.id_org == user.id_org).order_by(CmsSite.site_name))
    return {"playlists": [dict(row) for row in playlists.mappings()],
            "sites": [dict(row) for row in sites.mappings()]}


@router.post("/claim", status_code=201, dependencies=rights)
async def claim(body: Claim, user: Admin, db: Tenant):
    await _limit(f"admin:{user.id_user}", 10)
    await _limit(f"org:{user.id_org}", 30)
    await _validate_playlist_choice(db, user, body.id_playlist)
    playlist = await db.scalar(select(CmsPlaylist.id_playlist).where(
        CmsPlaylist.id_org == user.id_org, CmsPlaylist.id_playlist == body.id_playlist,
        CmsPlaylist.is_deleted.is_(False), published()).with_for_update(read=True))
    if playlist is None:
        raise HTTPException(422, "Publiez une playlist contenant au moins un élément")
    if body.id_site is not None and not await db.scalar(select(CmsSite.id_site).where(
        CmsSite.id_org == user.id_org, CmsSite.id_site == body.id_site
    )):
        raise HTTPException(404, "Site introuvable")

    # Serialise the name check per organisation. The row lock also excludes a
    # concurrent approval by a different organisation. Nothing commits separately.
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                     {"key": f"screen-pair:{user.id_org}"})
    if await db.scalar(select(CmsPlayer.id_player).where(
        CmsPlayer.id_org == user.id_org,
        func.lower(func.btrim(CmsPlayer.player_name)) == func.lower(body.player_name)
    ).limit(1)):
        raise HTTPException(409, "Un écran porte déjà ce nom dans cette organisation")

    key = digest("code", body.code)
    platform = await db.scalar(text("""
        SELECT platform FROM cms_screen_pairings
        WHERE code_hash=:key AND id_org IS NULL AND expires_at > clock_timestamp()
        FOR UPDATE
    """), {"key": key})
    if platform is None:
        raise HTTPException(410, "Code incorrect, expiré ou déjà utilisé")
    player = CmsPlayer(id_org=user.id_org, id_site=body.id_site, player_os=platform,
                       player_name=body.player_name)
    schedule = CmsSchedule(id_org=user.id_org, created_by=user.id_user, priority=0,
                           schedule_kind="content", id_playlist=body.id_playlist,
                           schedule_name=f"Continu · {body.player_name}")
    db.add_all([player, schedule])
    await db.flush()
    sid, pid = schedule.id_schedule, player.id_player
    target = {"target_type": "player", "target_id": pid}
    db.add_all([
        CmsScheduleRule(id_schedule=sid, rule_type="always"),
        CmsScheduleTarget(id_schedule=sid, **target),
        _audit(user, "create", schedule, {"targets": [target]}),
        CmsAuditLog(id_org=user.id_org, id_user=user.id_user, action="pair",
                    resource_type="player", resource_id=str(pid),
                    detail={"id_schedule": sid, "platform": platform}),
    ])
    claimed = await db.scalar(text("""
        UPDATE cms_screen_pairings SET id_org=:org,id_player=:pid,
            expires_at=clock_timestamp() + interval '75 seconds'
        WHERE code_hash=:key AND id_org IS NULL AND expires_at > clock_timestamp()
        RETURNING id_player
    """), {"org": user.id_org, "pid": pid, "key": key})
    if claimed is None:
        raise HTTPException(410, "Code expiré")
    await db.commit()
    return {"id_player": pid, "id_schedule": sid, "platform": platform}


@router.post("/poll")
async def poll(body: Poll, response: Response, db: Devices):
    response.headers["Cache-Control"] = "no-store"
    key = digest("device", body.device_secret.get_secret_value())
    row = (await db.execute(text("""
        SELECT id_org,id_player,delivered,receipt_hash FROM cms_screen_pairings
        WHERE device_hash=:key AND expires_at > clock_timestamp()
        FOR UPDATE
    """), {"key": key})).first()
    if row is None:
        raise HTTPException(410, "Association terminée ou expirée")
    if row.id_player is None:
        return {"status": "pending"}
    player = await db.scalar(select(CmsPlayer).where(
        CmsPlayer.id_player == row.id_player, CmsPlayer.id_org == row.id_org
    ).with_for_update())
    if player is None or player.last_seen_at is not None or player.status != "offline":
        raise HTTPException(410, "Association indisponible")

    # Retrying after a lost response must never mint or disclose a rotated token.
    # A successful connection or expiry closes this window. Retries do not extend it.
    def receipt(token: str) -> str:
        return digest("receipt", f"{key}/{body.delivery_id}/{token}")

    if row.delivered:
        token = player.player_token
        if not (body.delivery_id and token and row.receipt_hash and
                hmac.compare_digest(receipt(token), row.receipt_hash)):
            raise HTTPException(410, "Association terminée")
    else:
        if player.player_token is not None:
            raise HTTPException(410, "Association indisponible")
        token, expiry = create_player_token(row.id_player)
        player.player_token = token
        player.token_expires_at = expiry
        await db.execute(text("""
            UPDATE cms_screen_pairings SET delivered=true, receipt_hash=:receipt,
                expires_at=clock_timestamp() + interval '45 seconds'
            WHERE device_hash=:key
        """), {"key": key, "receipt": receipt(token) if body.delivery_id else None})
    await db.commit()
    return {"status": "paired", "id_player": row.id_player, "player_token": token}
