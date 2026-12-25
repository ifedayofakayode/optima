"""A small in-memory stand-in for Supabase, for tests only."""
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace


class Query:
    def __init__(self, db, table):
        self.db, self.table, self.filters, self.action, self.values = db, table, [], "select", None
        self.newest, self.most = None, None

    def select(self, *_, **__): return self
    def eq(self, k, v): self.filters.append(lambda r: str(r.get(k)) == str(v)); return self
    def gte(self, k, v): self.filters.append(lambda r: r[k] >= v); return self
    def lt(self, k, v): self.filters.append(lambda r: r[k] < v); return self
    def order(self, k, desc=False): self.newest = (k, desc); return self
    def limit(self, n): self.most = n; return self
    def insert(self, v): self.action, self.values = "insert", v; return self
    def upsert(self, v): self.action, self.values = "upsert", v; return self
    def update(self, v): self.action, self.values = "update", v; return self
    def delete(self): self.action = "delete"; return self

    def execute(self):
        if self.db.broken == self.table:
            raise RuntimeError("database is down")
        rows = self.db.tables.setdefault(self.table, [])
        now = datetime.now(timezone.utc).isoformat()
        if self.action == "upsert":
            rows[:] = [r for r in rows if r["user_id"] != self.values["user_id"]]
        if self.action in ("insert", "upsert"):
            defaults = {"id": str(uuid.uuid4()), "created_at": now, "updated_at": now}
            if self.table == "applications":
                defaults.update(status="questions", answers=[], resume=None, changes=[], letter=None)
            rows.append({**defaults, **self.values})
            found = [rows[-1]]
        else:
            found = [r for r in rows if all(f(r) for f in self.filters)]
            if self.action == "update":
                for r in found:
                    r.update(self.values)
            if self.action == "delete":
                rows[:] = [r for r in rows if r not in found]
        if self.newest:
            found = sorted(found, key=lambda r: r[self.newest[0]], reverse=self.newest[1])
        found = [dict(r) for r in found[: self.most]]
        return SimpleNamespace(data=found, count=len(found))


class FakeSupabase:
    def __init__(self):
        self.tables, self.broken = {"profiles": [{"plan": "free", "plan_expires_at": None}]}, None

    def table(self, name):
        return Query(self, name)
