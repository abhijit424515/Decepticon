from __future__ import annotations

import logging
import os
from typing import Any

from decepticon.middleware.kg_internal.falkordb_driver import FalkorDBDriverShim
from decepticon.skillogy.server.neo4j_backend import (
    Neo4jBackend,
    _lucene_query,
    _runtime_query,
)

log = logging.getLogger(__name__)


class FalkorDBBackend(Neo4jBackend):
    """Skillogy storage over FalkorDB (SKILLOGY_BACKEND=falkordb).

    Reuses every plain-Cypher method of ``Neo4jBackend`` verbatim through a
    neo4j-driver-shaped shim, and overrides only the methods whose index DDL
    or retrieval procedures are FalkorDB-specific.
    """

    def __init__(
        self,
        *,
        host: str,
        port: int,
        password: str = "",
        graph: str = "decepticon",
        max_rows: int = 200,
    ) -> None:
        # Deliberately bypass Neo4jBackend.__init__ (it builds a bolt driver).
        self._driver = FalkorDBDriverShim(host=host, port=int(port), password=password, graph=graph)
        self._database = graph
        self._max_rows = max_rows
        self._fulltext_ready = False
        self._vector_ready_dim: int | None = None

    @classmethod
    def from_env(cls) -> FalkorDBBackend:
        return cls(
            host=os.environ.get("SKILLOGY_FALKORDB_HOST", "").strip() or "falkordb",
            port=int(os.environ.get("SKILLOGY_FALKORDB_PORT", "").strip() or "6379"),
            password=os.environ.get("SKILLOGY_FALKORDB_PASSWORD", "").strip(),
            graph=os.environ.get("SKILLOGY_FALKORDB_GRAPH", "").strip() or "decepticon",
        )

    # ---- bundled-catalog ingest ----

    def bulk_ingest_cypher(self, cypher_text: str) -> int:
        """Apply the builder's MERGE/MATCH dump statement by statement.

        Splits on ``;\\n`` like the parent but also drops ``//`` line comments:
        FalkorDB rejects a comment-only query, and the dump opens with a block
        of ``//`` header lines. Skill bodies are single physical lines (newlines
        are ``\\n``-escaped in the dump), so stripping comment lines never cuts
        body text.
        """
        executed = 0
        with self._driver.session(database=self._database) as session:
            for raw in cypher_text.split(";\n"):
                stmt = (
                    "\n".join(
                        line for line in raw.splitlines() if not line.lstrip().startswith("//")
                    )
                    .strip()
                    .rstrip(";")
                    .rstrip()
                )
                if not stmt:
                    continue
                session.run(stmt)
                executed += 1
        return executed

    # ---- index DDL (FalkorDB: no index name, no IF NOT EXISTS) ----

    @staticmethod
    def _already_indexed(exc: Exception) -> bool:
        text = str(exc).lower()
        return "already indexed" in text or "already exists" in text

    def ensure_vector_index(self, dim: int) -> None:
        self._vector_ready_dim = None
        _, property_name = self._vector_names(dim)  # embedding_<int>, injection-safe
        dim_literal = int(dim)
        cypher = (
            f"CREATE VECTOR INDEX FOR (s:Skill) ON (s.{property_name}) "
            f"OPTIONS {{dimension: {dim_literal}, similarityFunction: 'cosine'}}"
        )
        with self._driver.session(database=self._database) as session:
            try:
                session.run(cypher)
            except Exception as exc:
                if not self._already_indexed(exc):
                    raise

    def ensure_fulltext_index(self) -> None:
        # FalkorDB's RediSearch full-text index stems with the English analyzer
        # by default — the kerberoast -> kerberoasting recall the corpus relies
        # on works without an explicit analyzer option.
        cypher = "CREATE FULLTEXT INDEX FOR (s:Skill) ON (s.name, s.description, s.when_to_use)"
        with self._driver.session(database=self._database) as session:
            try:
                session.run(cypher)
            except Exception as exc:
                if not self._already_indexed(exc):
                    raise
        self._fulltext_ready = True

    # FalkorDB has no db.awaitIndex / analyzer-introspection procedures.
    def _await_fulltext_index(self) -> None:
        return None

    def _available_fulltext_analyzers(self) -> set[str]:
        return set()

    def _existing_fulltext_analyzer(self) -> str | None:
        return None

    # ---- embedding writes (vecf32; Neo4j's setNodeVectorProperty is absent) ----

    def write_embeddings(self, rows: list[dict[str, Any]], dim: int) -> int:
        if not rows:
            return 0
        _, property_name = self._vector_names(dim)  # embedding_<int>, injection-safe
        cypher = (
            "UNWIND $rows AS row "
            "MATCH (s:Skill {path: row.path}) "
            f"SET s.{property_name} = vecf32(row.vector), s.embedding_input_sha256 = row.sha "
            "RETURN count(s) AS written"
        )
        with self._driver.session(database=self._database) as session:
            result = session.run(cypher, rows=rows).single()
        return 0 if result is None else int(result["written"])

    # ---- retrieval legs (FalkorDB db.idx.* procedures) ----

    @staticmethod
    def _falkor_fulltext_query(query: str | None) -> str:
        escaped = _lucene_query(query)  # Latin-letter gate + reserved-char escaping
        if not escaped:
            return ""
        # RediSearch intersects terms by default; OR-join tokens to keep the
        # Lucene-style default-OR recall the neo4j leg depends on.
        return " | ".join(token for token in escaped.split() if token)

    def _find_lexical(
        self,
        query: str | None,
        structured: list[str],
        acl_clause: str | None,
        shared: dict[str, Any],
        cand_n: int,
    ) -> list[dict[str, Any]]:
        ftq = self._falkor_fulltext_query(query)

        # No searchable text -> structured-only (plain Cypher, name-ordered).
        # ftq is empty iff _lucene_query(query) is empty, so this never reaches
        # the parent's Neo4j full-text procedure path.
        if not ftq:
            wheres = list(structured)
            if acl_clause:
                wheres.append(acl_clause)
            params = dict(shared)
            params["cand_n"] = cand_n
            cypher = (
                "MATCH (s:Skill) "
                f"WHERE {' AND '.join(wheres)} "
                f"{self._ENRICH_TAIL}"
                "WITH s, collect(DISTINCT t.id) AS matched_mitre, "
                "     collect(DISTINCT tg.name) AS matched_tags "
                f"RETURN {self._RETURN_FIELDS} "
                "ORDER BY name LIMIT $cand_n"
            )
            with self._driver.session(
                database=self._database, default_access_mode="READ"
            ) as session:
                return [dict(r) for r in session.run(_runtime_query(cypher), parameters=params)]

        if not getattr(self, "_fulltext_ready", False):
            return self._find_lexical_substring_fallback(
                query, structured, acl_clause, shared, cand_n
            )

        post_filters = list(structured)
        if acl_clause:
            post_filters.append(acl_clause)
        where = f"WHERE {' AND '.join(post_filters)} " if post_filters else ""
        params = dict(shared)
        params.update({"ftq": ftq, "cand_n": cand_n})
        cypher = (
            "CALL db.idx.fulltext.queryNodes('Skill', $ftq) YIELD node AS s, score "
            f"{where}"
            f"{self._ENRICH_TAIL}"
            "WITH s, score, collect(DISTINCT t.id) AS matched_mitre, "
            "     collect(DISTINCT tg.name) AS matched_tags "
            f"RETURN {self._RETURN_FIELDS} "
            "ORDER BY score DESC, name LIMIT $cand_n"
        )
        try:
            with self._driver.session(
                database=self._database, default_access_mode="READ"
            ) as session:
                return [dict(r) for r in session.run(_runtime_query(cypher), parameters=params)]
        except Exception as exc:
            log.warning(
                "skillogy FalkorDB full-text query failed (%s); substring fallback", exc
            )
            return self._find_lexical_substring_fallback(
                query, structured, acl_clause, shared, cand_n
            )

    def _find_semantic(
        self,
        query_vec: list[float],
        structured: list[str],
        acl_clause: str | None,
        shared: dict[str, Any],
        cand_n: int,
    ) -> list[dict[str, Any]]:
        post_filters = list(structured)
        if acl_clause:
            post_filters.append(acl_clause)
        _, property_name = self._vector_names(len(query_vec))  # injection-safe
        where = f"WHERE {' AND '.join(post_filters)} " if post_filters else ""
        params = dict(shared)
        params.update({"qvec": query_vec, "k": cand_n, "cand_n": cand_n})
        # FalkorDB's cosine score is a DISTANCE (lower == closer), the inverse of
        # Neo4j's similarity score, so order ascending to put nearest first.
        cypher = (
            f"CALL db.idx.vector.queryNodes('Skill', '{property_name}', $k, vecf32($qvec)) "
            "YIELD node AS s, score "
            f"{where}"
            f"{self._ENRICH_TAIL}"
            "WITH s, score, collect(DISTINCT t.id) AS matched_mitre, "
            "     collect(DISTINCT tg.name) AS matched_tags "
            f"RETURN {self._RETURN_FIELDS}, score "
            "ORDER BY score ASC LIMIT $cand_n"
        )
        with self._driver.session(
            database=self._database, default_access_mode="READ"
        ) as session:
            return [dict(r) for r in session.run(_runtime_query(cypher), parameters=params)]
