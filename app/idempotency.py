"""Transactional idempotency for journal and balance writes."""
import hashlib
import json
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy.exc import IntegrityError
from app.models import IdempotentOperation


def execute(db, key, principal, operation, payload, action):
    if not key:
        return action(True)
    if len(key) > 128 or not key.strip():
        raise HTTPException(422, "Idempotency-Key must contain 1-128 characters")
    identity = hashlib.sha256(json.dumps([principal, operation, key]).encode()).hexdigest()
    fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, allow_nan=False).encode()).hexdigest()
    row = IdempotentOperation(id=identity, request_hash=fingerprint)
    try:
        db.add(row)
        db.flush()  # Unique claim serializes duplicate requests at the database.
    except IntegrityError:
        db.rollback()
        existing = db.get(IdempotentOperation, identity)
        if existing is None or existing.request_hash != fingerprint:
            raise HTTPException(409, "Idempotency-Key already used with another payload")
        if existing.response_json is None:
            raise HTTPException(409, "Operation is still in progress")
        return json.loads(existing.response_json)
    try:
        result = action(False)
        row.response_json = json.dumps(jsonable_encoder(result), allow_nan=False)
        db.commit()
        return result
    except BaseException:
        db.rollback()
        raise
