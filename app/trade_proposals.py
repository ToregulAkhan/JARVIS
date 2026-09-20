"""Explicit consent is an HTTP action, never an LLM tool argument."""
import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException
from app.models import VoiceProposal
from app.config import settings


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def create_proposal(db, payload, principal):
    from app.api.schemas import TradeCreateRequest
    payload = TradeCreateRequest.model_validate(payload).model_dump()
    row = VoiceProposal(id=secrets.token_urlsafe(24), principal=principal,
                        payload=json.dumps(payload), expires_at=now() + timedelta(seconds=settings.VOICE_PENDING_TRADE_TTL_SECONDS))
    db.add(row)
    db.commit()
    return row.id


def authorize(db, proposal_id, principal):
    row = db.get(VoiceProposal, proposal_id)
    if not row or row.principal != principal or row.consumed or row.expires_at <= now():
        raise HTTPException(409, "Предложение устарело или уже исполнено")
    token = secrets.token_urlsafe(32)
    row.token_hash = hashlib.sha256(token.encode()).hexdigest()
    db.commit()
    return token


def confirm(db, proposal_id, token, principal):
    from app.api.service import prepare_or_create_trade
    row = db.get(VoiceProposal, proposal_id)
    if not row or row.principal != principal:
        raise HTTPException(404, "Предложение не найдено")
    # Claim and trade insert share a transaction; retries cannot consume twice.
    claimed = db.query(VoiceProposal).filter(
        VoiceProposal.id == proposal_id, VoiceProposal.principal == principal,
        VoiceProposal.consumed.is_(False), VoiceProposal.expires_at > now(),
        VoiceProposal.token_hash == hashlib.sha256(token.encode()).hexdigest(),
    ).update({"consumed": True}, synchronize_session=False)
    if not claimed:
        db.rollback()
        raise HTTPException(409, "Подтверждение недействительно или уже использовано")
    try:
        return prepare_or_create_trade(db, {**json.loads(row.payload), "confirmed": True})
    except Exception:
        db.rollback()
        raise


def is_pending(db, proposal_id, principal):
    row = db.get(VoiceProposal, proposal_id)
    return bool(row and row.principal == principal and not row.consumed and row.expires_at > now())
