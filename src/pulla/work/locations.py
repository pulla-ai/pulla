"""Routing hints for the single SQLite gateway, never an authorization or content cache."""

from collections import defaultdict
from threading import RLock


class OrderLocations:
    """Opening is the only operation that creates an owner or continuation edge.

    Rebuild from existing stores on first use. New opens add positive hints before
    commit: rollback or deletion can cause an extra lookup, never a false grant.
    PostgreSQL uses a live scoped lookup instead (multiple DB clients).
    """

    def __init__(self):
        self._lock = RLock()
        self._indexed = set()
        self._populated = set()
        self._owners = defaultdict(set)
        self._children = defaultdict(set)
        self._orders = {}

    def opened(self, kind, oid, owner, parent):
        with self._lock:
            self._orders[oid] = kind
            self._populated.add(kind)
            self._owners[owner].add(kind)
            if parent:
                self._children[parent].add(kind)

    def forget(self, kind):
        with self._lock:
            self._indexed.discard(kind)
            self._populated.discard(kind)
            self._orders = {oid: k for oid, k in self._orders.items() if k != kind}
            for bucket in (self._owners, self._children):
                for values in bucket.values():
                    values.discard(kind)

    def candidates(self, work, kinds, *, owner=None, parents=(), order_id=None):
        with self._lock:
            unseen = set(kinds) - self._indexed
        # Never hold the map lock across a database transaction. Registration can
        # race this scan; merging positive hints is idempotent in either order.
        for kind in unseen:
            store = work.store(kind)
            if store.path.is_file():
                with store.tx(False) as db:
                    orders = db.execute('SELECT id,owner FROM work_ledger_index').fetchall()
                    links = [row[0] for row in db.execute(
                        "SELECT DISTINCT json_extract(body,'$.origin.continues') FROM work "
                        "WHERE body!='' AND json_valid(body) AND json_extract(body,'$.origin.continues') IS NOT NULL"
                    )]
                with self._lock:
                    if orders:
                        self._populated.add(kind)
                    for oid, actor in orders:
                        self._orders[oid] = kind
                        self._owners[actor].add(kind)
                    for parent in links:
                        self._children[parent].add(kind)
            with self._lock:
                self._indexed.add(kind)
        with self._lock:
            candidates = self._populated if owner is None else self._owners.get(owner, set())
            if order_id:
                candidates = candidates.intersection((self._orders.get(order_id),))
            if parents:
                related = set().union(*(self._children.get(p, ()) for p in parents))
                candidates = candidates & related
            return sorted(candidates.intersection(kinds))
