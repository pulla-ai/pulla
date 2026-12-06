"""Offline fixtures are explicit test-only adapters, never production fallbacks."""
import os
from uuid import uuid4

import pytest

@pytest.fixture(autouse=True)
def scripted_runtime_adapter(monkeypatch):
    from pulla.sessions import service
    from scripted_runtime import ScriptedRuntime
    production = service.build_runtime
    def build(*, model=None, credential=None, **kwargs):
        if model is not None or credential is None or not credential.configured:
            return ScriptedRuntime(model=model)
        return production(credential=credential, **kwargs)
    monkeypatch.setattr(service, "build_runtime", build)


@pytest.fixture(autouse=True)
def local_test_identity(monkeypatch):
    monkeypatch.setenv("PULLA_ALLOW_INSECURE_HEADER_AUTH", "1")


@pytest.fixture(params=["sqlite", "postgres"])
def backend(request, monkeypatch):
    if request.param == "sqlite":
        monkeypatch.delenv("PULLA_DATABASE_URL", raising=False)
        yield request.param
        return
    url = os.environ.get("PULLA_TEST_DATABASE_URL")
    if not url:
        pytest.skip("PULLA_TEST_DATABASE_URL is required for the PostgreSQL suite")
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo
    from pulla.pg import pool
    schema = "test_" + uuid4().hex
    with psycopg.connect(url, autocommit=True) as db:
        db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        monkeypatch.setenv("PULLA_DATABASE_URL", make_conninfo(url, options="-csearch_path=" + schema))
        try:
            yield request.param
        finally:
            pool().close()
            db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
