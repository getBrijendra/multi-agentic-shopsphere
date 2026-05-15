"""Static checks on LLM-generated SQL before it runs (sqlglot).

- exactly one read-only SELECT statement
- every table referenced must be a known dataset of that source (or a CTE); no table functions
- columns the user may not see (from OPA) may only appear as plain output columns, which are
  then masked; using them inside expressions, filters, joins or aggregates is rejected so that
  values cannot leak indirectly (e.g. WHERE email LIKE 'a%', upper(email), count(distinct phone))
"""
from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp

FORBIDDEN = (exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Alter, exp.Command,
             exp.Merge, exp.TruncateTable)


class SQLRejected(Exception):
    pass


@dataclass
class ParsedQuery:
    tables: set[str]           # unqualified, lower-case physical table names
    tree: exp.Expression


def parse(sql: str, dialect: str, known_tables: set[str]) -> ParsedQuery:
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except sqlglot.errors.ParseError as e:
        raise SQLRejected(f"SQL could not be parsed: {e}") from e
    if len(statements) != 1:
        raise SQLRejected("Exactly one SQL statement is allowed.")
    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except)) and not tree.find(exp.Select):
        raise SQLRejected("Only SELECT queries are allowed.")
    if any(tree.find_all(*FORBIDDEN)):
        raise SQLRejected("Only read-only SELECT queries are allowed.")
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    tables = set()
    for t in tree.find_all(exp.Table):
        name = (t.name or "").lower()
        if not name or isinstance(t.this, (exp.Anonymous, exp.Func)):
            raise SQLRejected("Table functions (read_csv, read_parquet, ...) are not allowed; use the dataset views.")
        if name in ctes:
            continue
        if name not in known_tables:
            raise SQLRejected(f"Unknown table '{name}'. Allowed: {sorted(known_tables)}")
        tables.add(name)
    return ParsedQuery(tables=tables, tree=tree)


def check_masked_usage(pq: ParsedQuery, masked: set[str]) -> None:
    """Reject queries that use masked columns anywhere except as a plain projected column."""
    if not masked:
        return
    allowed_nodes = set()
    for select in pq.tree.find_all(exp.Select):
        for proj in select.expressions:
            node = proj.this if isinstance(proj, exp.Alias) else proj
            if isinstance(node, exp.Column):
                allowed_nodes.add(id(node))
    for col in pq.tree.find_all(exp.Column):
        if col.name.lower() in masked and id(col) not in allowed_nodes:
            raise SQLRejected(f"Column '{col.name}' is restricted for your role; it can only be returned "
                              f"(masked), not used in filters, joins, expressions or aggregates.")


def output_columns_to_mask(pq: ParsedQuery, masked: set[str], result_columns: list[str]) -> set[str]:
    """Result column names that must be masked (handles aliases and SELECT *)."""
    if not masked:
        return set()
    out = {c for c in result_columns if c.lower() in masked}            # SELECT * or same-name output
    outer = pq.tree if isinstance(pq.tree, exp.Select) else pq.tree.find(exp.Select)
    for proj in outer.expressions:
        node = proj.this if isinstance(proj, exp.Alias) else proj
        if isinstance(node, exp.Column) and node.name.lower() in masked:
            out.add(proj.alias_or_name)
    return out
