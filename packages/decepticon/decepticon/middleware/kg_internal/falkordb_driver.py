from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any


def _unwrap(cypher: Any) -> str:
    text = getattr(cypher, "text", None)
    return text if isinstance(text, str) else str(cypher)


def _header_names(result: Any) -> list[str]:
    names: list[str] = []
    for col in getattr(result, "header", None) or []:
        if isinstance(col, (list, tuple)):
            names.append(str(col[-1]))
        else:
            names.append(str(col))
    return names


def _rows_to_dicts(result: Any) -> list[dict[str, Any]]:
    names = _header_names(result)
    rows = getattr(result, "result_set", None) or []
    out: list[dict[str, Any]] = []
    for row in rows:
        if names and len(names) == len(row):
            out.append(dict(zip(names, row)))
        else:
            out.append({str(i): value for i, value in enumerate(row)})
    return out


class _Result(list):
    def single(self) -> dict[str, Any] | None:
        return self[0] if self else None

    def consume(self) -> None:
        return None

    def fetch(self, n: int) -> list[dict[str, Any]]:
        return list(self[: max(0, int(n))])

    def data(self) -> list[dict[str, Any]]:
        return list(self)


class _Tx:
    def __init__(self, graph: Any, *, write: bool) -> None:
        self._graph = graph
        self._write = write

    def run(self, cypher: Any, parameters: dict[str, Any] | None = None, **kwargs: Any) -> _Result:
        params = {**(parameters or {}), **kwargs}
        text = _unwrap(cypher)
        result = self._graph.query(text, params) if self._write else self._graph.ro_query(text, params)
        return _Result(_rows_to_dicts(result))


class _Session:
    def __init__(self, graph: Any, *, write: bool) -> None:
        self._graph = graph
        self._write = write

    def __enter__(self) -> _Session:
        return self

    def __exit__(self, *_exc: Any) -> None:
        return None

    def run(self, cypher: Any, parameters: dict[str, Any] | None = None, **kwargs: Any) -> _Result:
        return _Tx(self._graph, write=self._write).run(cypher, parameters, **kwargs)

    def execute_read(self, fn: Callable[[_Tx], Any]) -> Any:
        return fn(_Tx(self._graph, write=False))

    def execute_write(self, fn: Callable[[_Tx], Any]) -> Any:
        return fn(_Tx(self._graph, write=True))


class FalkorDBDriverShim:
    """Presents the subset of the neo4j driver surface that KGStore and the
    skillogy backend use, over FalkorDB's native client, so the existing
    Cypher runs unchanged. ``database`` on ``session()`` selects the FalkorDB
    graph; ``default_access_mode='READ'`` routes to GRAPH.RO_QUERY."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        password: str = "",
        graph: str = "decepticon",
    ) -> None:
        from falkordb import FalkorDB

        self._graph_name = graph
        kwargs: dict[str, Any] = {"host": host, "port": int(port)}
        if password:
            kwargs["password"] = password
        self._db = FalkorDB(**kwargs)

    def session(
        self,
        *,
        database: str | None = None,
        default_access_mode: str | None = None,
        **_ignored: Any,
    ) -> _Session:
        graph = self._db.select_graph(database or self._graph_name)
        write = (default_access_mode or "WRITE").upper() != "READ"
        return _Session(graph, write=write)

    def close(self) -> None:
        try:
            self._db.connection.close()
        except Exception:
            pass


def shim_from_env(database: str = "decepticon") -> FalkorDBDriverShim:
    """Build a shim from DECEPTICON_FALKORDB_* env; ``database`` is the default
    graph name when DECEPTICON_FALKORDB_GRAPH is unset."""
    host = os.environ.get("DECEPTICON_FALKORDB_HOST", "").strip() or "falkordb"
    port = int(os.environ.get("DECEPTICON_FALKORDB_PORT", "").strip() or "6379")
    password = os.environ.get("DECEPTICON_FALKORDB_PASSWORD", "").strip()
    graph = os.environ.get("DECEPTICON_FALKORDB_GRAPH", "").strip() or database or "decepticon"
    return FalkorDBDriverShim(host=host, port=port, password=password, graph=graph)
