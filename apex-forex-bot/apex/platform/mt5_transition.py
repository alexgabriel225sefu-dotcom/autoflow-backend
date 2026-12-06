"""Serialize MT5 lifecycle changes with automation transitions and enqueue."""
from contextlib import contextmanager
from functools import wraps
import threading
import uuid

from apex import user_store

_local_locks = tuple(threading.Lock() for _ in range(64))


class Busy(RuntimeError):
    pass


@contextmanager
def hold(user_id):
    uid = str(user_id)
    if not user_store._USE_REDIS:
        lock = _local_locks[hash(uid) % len(_local_locks)]
        if not lock.acquire(blocking=False):
            raise Busy("MT5 account transition in progress")
        try:
            yield
        finally:
            lock.release()
        return

    key = f"mt5transition:{uid}"
    owner = uuid.uuid4().hex
    if not user_store.claim_value(key, owner, ttl_s=120):
        raise Busy("MT5 account transition busy or store unavailable")
    try:
        yield
    finally:
        user_store.release_claim(key, owner)


def serialized(refusal, *, linked_only=False):
    def decorate(fn):
        @wraps(fn)
        def run(user_id, *args, **kwargs):
            if linked_only:
                try:
                    rec = user_store.load(str(user_id))
                except Exception:
                    # Preserve the automation route's normal store-failure
                    # handling before it can reach an engine transition.
                    return fn(user_id, *args, **kwargs)
                if not rec.get("mt5_bridge_secret") and rec.get("broker_kind") != "mt5":
                    return fn(user_id, *args, **kwargs)
            try:
                with hold(user_id):
                    return fn(user_id, *args, **kwargs)
            except Busy as exc:
                raise refusal("MT5_TRANSITION_BUSY", str(exc)) from exc

        return run

    return decorate
