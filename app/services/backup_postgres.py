"""PostgreSQL backup and restore service with guarded handles and atomic transactions.

Exported classes and functions:
- BackupRestoreError: Exception raised for any backup or restore validation/execution failure.
- DatabaseIdentity: Frozen dataclass identifying a PostgreSQL database instance.
- DatabaseHandle: Frozen dataclass wrapping a guarded engine and verification callback.
- backup_database(source, *, created_at, after_table=None): Extract database snapshot into backup document.
- restore_database(document, *, source, target, after_table=None): Restore validated document into clean target database.
"""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Integer,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    text,
)

from app.services.backup_format import (
    BackupValidationError,
    build_document,
    validate_document,
)
from app.services.backup_schema import (
    SCHEMA_VERSION,
    SCHEMA_VERSION_V2,
    SCHEMA_VERSION_V3,
    SUPPORTED_SCHEMA_VERSIONS,
    migrate_document_to_current,
    supported_metadata,
    table_columns,
)

TABLES_WITH_ID_SEQUENCE = [
    "api_token_vault",
    "portfolio_snapshots",
    "position_records",
    "order_history",
    "muse_config",
    "muse_positions",
    "muse_orders",
    "muse_alerts",
    "muse_alert_events",
    "muse_nav_snapshots",
    "muse_order_previews",
    "visitor_sessions",
    "visitor_positions",
    "visitor_orders",
]


class BackupRestoreError(ValueError):
    """Raised on any preflight, validation, database, or hook failure."""


@dataclass(frozen=True)
class DatabaseIdentity:
    data_directory: str
    server_pid: int
    database: str


@dataclass(frozen=True)
class DatabaseHandle:
    engine: Any = field(repr=False)
    verify: Callable[[Any], DatabaseIdentity] = field(repr=False)


def _check_handle(handle: Any, role: str) -> None:
    if not isinstance(handle, DatabaseHandle):
        raise BackupRestoreError(f"{role} must be a DatabaseHandle instance") from None
    if getattr(handle.engine, "dialect", None) is None or handle.engine.dialect.name != "postgresql":
        raise BackupRestoreError(f"{role} engine must use postgresql dialect") from None
    if not callable(handle.verify):
        raise BackupRestoreError(f"{role} handle verify must be a callable") from None


def _validate_identity(ident: Any, role: str) -> None:
    if not isinstance(ident, DatabaseIdentity):
        raise BackupRestoreError(f"{role} identity must be a DatabaseIdentity instance") from None
    if not isinstance(ident.data_directory, str) or not ident.data_directory:
        raise BackupRestoreError(f"{role} identity data_directory must be a nonempty string") from None
    if not isinstance(ident.database, str) or not ident.database:
        raise BackupRestoreError(f"{role} identity database must be a nonempty string") from None
    if isinstance(ident.server_pid, bool) or not isinstance(ident.server_pid, int) or ident.server_pid <= 0:
        raise BackupRestoreError(f"{role} identity server_pid must be a positive integer") from None


def _validate_in_memory(document: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
    """Validate document structure, SQL types, ranges, nullability, precision, scale, and constraints."""
    if not isinstance(document, dict):
        raise BackupRestoreError("document must be an object") from None
    schema_v = document.get("schema_version")
    if schema_v not in SUPPORTED_SCHEMA_VERSIONS:
        raise BackupRestoreError("document validation failed against schema contract") from None

    try:
        decoded_tables = validate_document(
            document,
            expected_schema_version=schema_v,
            expected_table_columns=table_columns(schema_v),
        )
    except BackupValidationError:
        raise BackupRestoreError("document validation failed against schema contract") from None
    except Exception:
        raise BackupRestoreError("unexpected document validation error") from None

    metadata = supported_metadata(schema_v)

    for table in metadata.tables.values():
        tname = table.name
        rows = decoded_tables[tname]
        seen_pks = set()

        # Collect distinct unique column sets (both single-column col.unique and UniqueConstraint)
        unique_col_sets = []
        for constraint in table.constraints:
            if isinstance(constraint, UniqueConstraint):
                cols = tuple(c.name for c in constraint.columns)
                if cols not in unique_col_sets:
                    unique_col_sets.append(cols)
        for col in table.columns:
            if col.unique:
                cols = (col.name,)
                if cols not in unique_col_sets:
                    unique_col_sets.append(cols)

        seen_uniques = {cols: set() for cols in unique_col_sets}

        for row in rows:
            # 1. Type, range, nullability, and precision/scale validation
            for col in table.columns:
                val = row[col.name]

                # Nullability check
                if col.nullable is False and val is None:
                    raise BackupRestoreError(f"{tname}.{col.name}: non-nullable column contains null") from None

                if val is not None:
                    # Integer and BigInteger checks
                    if isinstance(col.type, (Integer, BigInteger)):
                        if isinstance(val, bool):
                            raise BackupRestoreError(f"{tname}.{col.name}: type mismatch (expected integer, got bool)") from None
                        if not isinstance(val, int):
                            raise BackupRestoreError(f"{tname}.{col.name}: type mismatch (expected integer)") from None
                        if isinstance(col.type, BigInteger):
                            if not (-9223372036854775808 <= val <= 9223372036854775807):
                                raise BackupRestoreError(f"{tname}.{col.name}: integer range overflow") from None
                        else:
                            if not (-2147483648 <= val <= 2147483647):
                                raise BackupRestoreError(f"{tname}.{col.name}: integer range overflow") from None

                    # Boolean check
                    elif isinstance(col.type, Boolean):
                        if not isinstance(val, bool):
                            raise BackupRestoreError(f"{tname}.{col.name}: type mismatch (expected boolean)") from None

                    # Text check (MUST check before String because Text is a subclass of String)
                    elif isinstance(col.type, Text):
                        if not isinstance(val, str):
                            raise BackupRestoreError(f"{tname}.{col.name}: type mismatch (expected text)") from None

                    # String check
                    elif isinstance(col.type, String):
                        if not isinstance(val, str):
                            raise BackupRestoreError(f"{tname}.{col.name}: type mismatch (expected string)") from None
                        if col.type.length is not None and len(val) > col.type.length:
                            raise BackupRestoreError(f"{tname}.{col.name}: string length exceeds maximum limit") from None

                    # DateTime check
                    elif isinstance(col.type, DateTime):
                        if not isinstance(val, datetime):
                            raise BackupRestoreError(f"{tname}.{col.name}: type mismatch (expected datetime)") from None
                        if val.tzinfo is None or val.utcoffset() is None:
                            raise BackupRestoreError(f"{tname}.{col.name}: datetime must be timezone-aware") from None

                    # Numeric check
                    elif isinstance(col.type, Numeric):
                        if isinstance(val, bool) or not isinstance(val, Decimal):
                            raise BackupRestoreError(f"{tname}.{col.name}: type mismatch (expected Decimal)") from None
                        if not val.is_finite():
                            raise BackupRestoreError(f"{tname}.{col.name}: Decimal must be finite") from None
                        precision = col.type.precision or 15
                        scale = col.type.scale or 2
                        target_exp = Decimal(10) ** -scale
                        try:
                            quantized = val.quantize(target_exp)
                        except Exception:
                            raise BackupRestoreError(f"{tname}.{col.name}: numeric scale or range overflow") from None
                        if quantized != val:
                            raise BackupRestoreError(f"{tname}.{col.name}: numeric scale or range overflow") from None
                        int_part = abs(int(val))
                        max_int = (10 ** (precision - scale)) - 1
                        if int_part > max_int:
                            raise BackupRestoreError(f"{tname}.{col.name}: numeric scale or range overflow") from None

            # 2. Primary key uniqueness check
            pk_val = tuple(row[c.name] for c in table.primary_key.columns)
            if pk_val in seen_pks:
                raise BackupRestoreError(f"{tname}: duplicate primary key constraint violation") from None
            seen_pks.add(pk_val)

            # 3. Unique constraints (single-column and composite, deduplicated)
            for cols in unique_col_sets:
                vals = tuple(row[c] for c in cols)
                if any(v is None for v in vals):
                    continue
                if vals in seen_uniques[cols]:
                    raise BackupRestoreError(f"{tname}: duplicate unique constraint violation on {list(cols)}") from None
                seen_uniques[cols].add(vals)

    # 4. Foreign Key integrity checks
    # position_records.snapshot_id -> portfolio_snapshots.id
    valid_snapshots = {r["id"] for r in decoded_tables["portfolio_snapshots"]}
    for r in decoded_tables["position_records"]:
        if r["snapshot_id"] is not None and r["snapshot_id"] not in valid_snapshots:
            raise BackupRestoreError("position_records.snapshot_id: foreign key reference not found in target table") from None

    # muse_alert_events.alert_id -> muse_alerts.id
    valid_alerts = {r["id"] for r in decoded_tables["muse_alerts"]}
    for r in decoded_tables["muse_alert_events"]:
        if r["alert_id"] is not None and r["alert_id"] not in valid_alerts:
            raise BackupRestoreError("muse_alert_events.alert_id: foreign key reference not found in target table") from None

    # visitor_positions.session_id -> visitor_sessions.id
    valid_sessions = {r["id"] for r in decoded_tables["visitor_sessions"]}
    for r in decoded_tables["visitor_positions"]:
        if r["session_id"] not in valid_sessions:
            raise BackupRestoreError("visitor_positions.session_id: foreign key reference not found in target table") from None

    # visitor_orders.session_id -> visitor_sessions.id
    for r in decoded_tables["visitor_orders"]:
        if r["session_id"] not in valid_sessions:
            raise BackupRestoreError("visitor_orders.session_id: foreign key reference not found in target table") from None

    return decoded_tables


def _validate_source_schema(conn: Any, expected_metadata: Any) -> None:
    """Validate that actual public schema objects, columns, types, nullability, PK, and FK match supported metadata."""
    # 1. Check all public objects (tables, views, materialized views, foreign tables)
    res_objects = conn.execute(text(
        "SELECT c.relname, c.relkind "
        "FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' "
        "  AND c.relkind IN ('r', 'v', 'm', 'f', 'p')"
    )).fetchall()
    for relname, relkind in res_objects:
        if relkind != "r":
            raise BackupRestoreError(f"unsupported public schema object {relname} of kind {relkind}") from None

    actual_tables = {r[0] for r in res_objects}
    expected_tables = set(expected_metadata.tables.keys())
    if actual_tables != expected_tables:
        raise BackupRestoreError("source public schema tables mismatch supported metadata") from None

    # 2. Check columns, nullability, and types for every table
    cols_query = text(
        "SELECT table_name, column_name, is_nullable, data_type, "
        "       character_maximum_length, numeric_precision, numeric_scale "
        "FROM information_schema.columns "
        "WHERE table_schema = 'public'"
    )
    cols_res = conn.execute(cols_query).fetchall()
    actual_cols_by_table: Dict[str, Dict[str, Any]] = {}
    for tname, cname, is_null, dtype, char_len, num_prec, num_scale in cols_res:
        if tname not in actual_cols_by_table:
            actual_cols_by_table[tname] = {}
        actual_cols_by_table[tname][cname] = {
            "is_nullable": is_null == "YES",
            "data_type": dtype.lower(),
            "char_len": char_len,
            "num_prec": num_prec,
            "num_scale": num_scale,
        }

    for tname, table in expected_metadata.tables.items():
        if tname not in actual_cols_by_table:
            raise BackupRestoreError(f"source table {tname} missing in information_schema") from None
        actual_cols = actual_cols_by_table[tname]
        expected_cols = {c.name: c for c in table.columns}
        if set(actual_cols.keys()) != set(expected_cols.keys()):
            raise BackupRestoreError(f"source table {tname} column set differs from supported metadata") from None

        for cname, exp_col in expected_cols.items():
            act_info = actual_cols[cname]
            if act_info["is_nullable"] != bool(exp_col.nullable):
                raise BackupRestoreError(f"source column {tname}.{cname} nullability mismatch") from None

            if isinstance(exp_col.type, BigInteger):
                if act_info["data_type"] != "bigint":
                    raise BackupRestoreError(f"source column {tname}.{cname} type mismatch") from None
            elif isinstance(exp_col.type, Integer):
                if act_info["data_type"] not in ("integer", "int"):
                    raise BackupRestoreError(f"source column {tname}.{cname} type mismatch") from None
            elif isinstance(exp_col.type, Numeric):
                if act_info["data_type"] != "numeric":
                    raise BackupRestoreError(f"source column {tname}.{cname} type mismatch") from None
                if act_info["num_prec"] != exp_col.type.precision or act_info["num_scale"] != exp_col.type.scale:
                    raise BackupRestoreError(f"source column {tname}.{cname} numeric precision/scale mismatch") from None
            elif isinstance(exp_col.type, Text):
                if act_info["data_type"] != "text":
                    raise BackupRestoreError(f"source column {tname}.{cname} type mismatch") from None
            elif isinstance(exp_col.type, String):
                if act_info["data_type"] != "character varying":
                    raise BackupRestoreError(f"source column {tname}.{cname} type mismatch") from None
                if exp_col.type.length and act_info["char_len"] != exp_col.type.length:
                    raise BackupRestoreError(f"source column {tname}.{cname} string length mismatch") from None
            elif isinstance(exp_col.type, Boolean):
                if act_info["data_type"] != "boolean":
                    raise BackupRestoreError(f"source column {tname}.{cname} type mismatch") from None
            elif isinstance(exp_col.type, DateTime):
                if exp_col.type.timezone:
                    if act_info["data_type"] != "timestamp with time zone":
                        raise BackupRestoreError(f"source column {tname}.{cname} timezone type mismatch") from None
                else:
                    if act_info["data_type"] != "timestamp without time zone":
                        raise BackupRestoreError(f"source column {tname}.{cname} timezone type mismatch") from None

    # 3. Check all constraints on public tables for unsupported types and deferrable semantics
    con_all_query = text(
        "SELECT c.relname AS table_name, con.conname AS constraint_name, "
        "       con.contype AS constraint_type, con.condeferrable, con.condeferred "
        "FROM pg_constraint con "
        "JOIN pg_class c ON c.oid = con.conrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public'"
    )
    for tname, cname, ctype, cdef, cdeferred in conn.execute(con_all_query).fetchall():
        if cdef or cdeferred:
            raise BackupRestoreError(f"source table {tname} has unsupported deferrable constraint {cname}") from None
        if ctype not in ("p", "f", "u"):
            raise BackupRestoreError(f"source table {tname} has unsupported constraint {cname} of type {ctype}") from None

    # 4. Check primary keys
    pk_query = text(
        "SELECT c.relname AS table_name, a.attname AS column_name "
        "FROM pg_constraint con "
        "JOIN pg_class c ON c.oid = con.conrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = ANY(con.conkey) "
        "WHERE n.nspname = 'public' AND con.contype = 'p'"
    )
    pk_rows = conn.execute(pk_query).fetchall()
    actual_pks: Dict[str, set] = {}
    for tname, cname in pk_rows:
        actual_pks.setdefault(tname, set()).add(cname)

    for tname, table in expected_metadata.tables.items():
        exp_pk = {c.name for c in table.primary_key.columns}
        act_pk = actual_pks.get(tname, set())
        if exp_pk != act_pk:
            raise BackupRestoreError(f"source table {tname} primary key mismatch") from None

    # 5. Check foreign keys (validate referenced namespace is strictly 'public' and semantics match)
    fk_query = text(
        "SELECT c.relname AS table_name, a.attname AS column_name, "
        "       nf.nspname AS foreign_schema, cf.relname AS foreign_table, "
        "       af.attname AS foreign_column, con.condeferrable, con.condeferred "
        "FROM pg_constraint con "
        "JOIN pg_class c ON c.oid = con.conrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "CROSS JOIN LATERAL unnest(con.conkey, con.confkey) AS u(attnum, fattnum) "
        "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = u.attnum "
        "JOIN pg_class cf ON cf.oid = con.confrelid "
        "JOIN pg_namespace nf ON nf.oid = cf.relnamespace "
        "JOIN pg_attribute af ON af.attrelid = cf.oid AND af.attnum = u.fattnum "
        "WHERE n.nspname = 'public' AND con.contype = 'f'"
    )
    fk_rows = conn.execute(fk_query).fetchall()
    actual_fks: Dict[str, set] = {}
    for tname, cname, fschema, ftname, fcname, cdef, cdeferred in fk_rows:
        if fschema != "public":
            raise BackupRestoreError(f"source table {tname} foreign key references non-public schema {fschema}") from None
        if cdef or cdeferred:
            raise BackupRestoreError(f"source table {tname} has unsupported deferrable foreign key") from None
        actual_fks.setdefault(tname, set()).add((cname, f"{ftname}.{fcname}"))

    for tname, table in expected_metadata.tables.items():
        exp_fks = {(c.name, f.target_fullname) for c in table.columns for f in c.foreign_keys}
        act_fks = actual_fks.get(tname, set())
        if exp_fks != act_fks:
            raise BackupRestoreError(f"source table {tname} foreign key mismatch") from None

    # 6. Check unique constraints and unique indexes
    uniq_query = text(
        "SELECT c.relname AS table_name, ci.relname AS index_name, "
        "       x.indisvalid, "
        "       (x.indpred IS NOT NULL) AS is_partial, "
        "       (x.indexprs IS NOT NULL) AS has_expressions, "
        "       x.indnatts, x.indnkeyatts, "
        "       x.indnullsnotdistinct, "
        "       array_agg(a.attname ORDER BY array_position(x.indkey, a.attnum)) AS cols "
        "FROM pg_index x "
        "JOIN pg_class c ON c.oid = x.indrelid "
        "JOIN pg_class ci ON ci.oid = x.indexrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "LEFT JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = ANY(x.indkey) "
        "WHERE n.nspname = 'public' "
        "  AND x.indisunique "
        "  AND NOT x.indisprimary "
        "GROUP BY c.relname, ci.relname, x.indexrelid, x.indisvalid, (x.indpred IS NOT NULL), (x.indexprs IS NOT NULL), x.indnatts, x.indnkeyatts, x.indnullsnotdistinct, x.indkey"
    )
    uniq_rows = conn.execute(uniq_query).fetchall()
    actual_uniques: Dict[str, Set[frozenset]] = {}
    for tname, iname, is_valid, is_partial, has_expr, indnatts, indnkeyatts, is_nulls_not_distinct, ucols in uniq_rows:
        if not is_valid:
            raise BackupRestoreError(f"source table {tname} has invalid unique index {iname}") from None
        if is_partial:
            raise BackupRestoreError(f"source table {tname} has unsupported partial unique index {iname}") from None
        if has_expr or any(c is None for c in ucols):
            raise BackupRestoreError(f"source table {tname} has unsupported expression unique index {iname}") from None
        if indnatts != indnkeyatts:
            raise BackupRestoreError(f"source table {tname} has unsupported include columns in unique index {iname}") from None
        if is_nulls_not_distinct:
            raise BackupRestoreError(f"source table {tname} has unsupported nulls-not-distinct unique index {iname}") from None

        col_set = frozenset(ucols)
        t_uniques = actual_uniques.setdefault(tname, set())
        if col_set in t_uniques:
            raise BackupRestoreError(f"source table {tname} has duplicate unique index {iname} on {sorted(ucols)}") from None
        t_uniques.add(col_set)

    for tname, table in expected_metadata.tables.items():
        exp_uniques: Set[frozenset] = set()
        for con in table.constraints:
            if isinstance(con, UniqueConstraint):
                exp_uniques.add(frozenset(c.name for c in con.columns))
        for col in table.columns:
            if col.unique:
                exp_uniques.add(frozenset([col.name]))
        for idx in table.indexes:
            if idx.unique:
                exp_uniques.add(frozenset(c.name for c in idx.columns))

        act_uniques = actual_uniques.get(tname, set())
        if exp_uniques != act_uniques:
            raise BackupRestoreError(f"source table {tname} unique constraint/index mismatch") from None


def backup_database(
    source: DatabaseHandle,
    *,
    created_at: datetime,
    schema_version: str = SCHEMA_VERSION,
    after_table: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Capture a consistent snapshot of supported tables in a single read-only transaction."""
    _check_handle(source, "source")
    if not isinstance(created_at, datetime):
        raise BackupRestoreError("created_at must be a datetime") from None
    if created_at.tzinfo is None or created_at.utcoffset() is None:
        raise BackupRestoreError("created_at must be timezone-aware") from None

    try:
        with source.engine.connect() as conn:
            conn = conn.execution_options(isolation_level="REPEATABLE READ")
            with conn.begin():
                conn.execute(text("SET LOCAL search_path = public;"))
                conn.execute(text("SET TRANSACTION READ ONLY;"))
                try:
                    identity = source.verify(conn)
                except Exception:
                    raise BackupRestoreError("source identity verification failed") from None
                _validate_identity(identity, "source")

                if schema_version not in SUPPORTED_SCHEMA_VERSIONS:
                    raise BackupRestoreError("unsupported backup schema_version") from None
                expected_metadata = supported_metadata(schema_version)
                _validate_source_schema(conn, expected_metadata)

                tables_data: Dict[str, List[Dict[str, Any]]] = {}
                table_cols: Dict[str, List[str]] = {}

                for table in expected_metadata.sorted_tables:
                    tname = table.name
                    cols = [c.name for c in table.columns]
                    table_cols[tname] = cols
                    pk_cols = [c.name for c in table.primary_key.columns]
                    if pk_cols:
                        order_clause = ", ".join(f'"{c}"' for c in pk_cols)
                        query = text(f'SELECT * FROM public."{tname}" ORDER BY {order_clause}')
                    else:
                        query = text(f'SELECT * FROM public."{tname}"')

                    rows = conn.execute(query).mappings().fetchall()
                    table_rows = []
                    for r in rows:
                        table_rows.append({c: r[c] for c in cols})
                    tables_data[tname] = table_rows

                    if after_table is not None:
                        try:
                            after_table(tname)
                        except Exception:
                            raise BackupRestoreError(f"after_table hook failed on table {tname}") from None

        return build_document(
            schema_version=schema_version,
            table_columns=table_cols,
            tables=tables_data,
            created_at=created_at,
        )
    except BackupRestoreError:
        raise
    except BackupValidationError:
        raise BackupRestoreError("backup document construction failed against format contract") from None
    except Exception:
        raise BackupRestoreError("database backup operation failed") from None


def restore_database(
    document: Dict[str, Any],
    *,
    source: DatabaseHandle,
    target: DatabaseHandle,
    after_table: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """Restore validated document into target database in a single atomic transaction."""
    _check_handle(source, "source")
    _check_handle(target, "target")

    # 1. In-memory document and constraint validation BEFORE any database operations
    decoded_tables = _validate_in_memory(document)

    # 2. Verify source server identity
    try:
        with source.engine.connect() as src_conn:
            src_ident = source.verify(src_conn)
    except Exception:
        raise BackupRestoreError("source identity verification failed") from None
    _validate_identity(src_ident, "source")

    # 3. Target database operations within ONE atomic transaction
    try:
        with target.engine.connect() as tgt_conn:
            tgt_conn = tgt_conn.execution_options(isolation_level="READ COMMITTED")
            with tgt_conn.begin():
                tgt_conn.execute(text("SET LOCAL search_path = public;"))

                # Verify target identity on this exact connection/transaction
                try:
                    tgt_ident = target.verify(tgt_conn)
                except Exception:
                    raise BackupRestoreError("target identity verification failed") from None
                _validate_identity(tgt_ident, "target")

                src_key = (src_ident.data_directory, src_ident.server_pid, src_ident.database)
                tgt_key = (tgt_ident.data_directory, tgt_ident.server_pid, tgt_ident.database)
                if src_key == tgt_key:
                    raise BackupRestoreError("source and target databases cannot have identical identity") from None

                # Reject if public schema has existing tables, views, materialized views, foreign tables, or sequences
                res_objects = tgt_conn.execute(text(
                    "SELECT c.relname, c.relkind "
                    "FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' "
                    "  AND c.relkind IN ('r', 'v', 'm', 'f', 'p', 'S')"
                )).fetchall()
                if res_objects:
                    raise BackupRestoreError("target database public schema is not empty (tables, views, or sequences exist)") from None

                # Create supported schema in target
                schema_v = document.get("schema_version")
                if not isinstance(schema_v, str) or schema_v not in SUPPORTED_SCHEMA_VERSIONS:
                    raise BackupRestoreError(f"unsupported or unknown backup schema_version '{schema_v}'") from None
                metadata = supported_metadata(schema_v)
                metadata.create_all(bind=tgt_conn)

                # Insert data in dependency order
                for table in metadata.sorted_tables:
                    rows = decoded_tables[table.name]
                    if rows:
                        tgt_conn.execute(table.insert(), rows)

                    if after_table is not None:
                        try:
                            after_table(table.name)
                        except Exception:
                            raise BackupRestoreError(f"after_table hook failed on table {table.name}") from None

                # Synchronize autoincrement sequences
                for tbl in TABLES_WITH_ID_SEQUENCE:
                    seq_name = tgt_conn.execute(
                        text(f"SELECT pg_get_serial_sequence('public.\"{tbl}\"', 'id')")
                    ).scalar()
                    if not seq_name:
                        raise BackupRestoreError(f"expected autoincrement sequence for table {tbl} is missing") from None

                    max_id = tgt_conn.execute(
                        text(f'SELECT MAX(id) FROM public."{tbl}"')
                    ).scalar()

                    if max_id is not None and max_id > 0:
                        tgt_conn.execute(
                            text("SELECT setval(:seq, :val, true)"),
                            {"seq": seq_name, "val": max_id},
                        )
                    else:
                        tgt_conn.execute(
                            text("SELECT setval(:seq, 1, false)"),
                            {"seq": seq_name},
                        )

        return {
            "row_counts": dict(document["row_counts"]),
            "sha256": str(document["sha256"]),
        }
    except BackupRestoreError:
        raise
    except Exception:
        raise BackupRestoreError("restore database operation failed") from None
