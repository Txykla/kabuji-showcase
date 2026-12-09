import json
import math
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from typing import Any, Dict, List


class BackupValidationError(ValueError):
    """Raised when a backup document or value is invalid."""


_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MAX_DOCUMENT_BYTES = 16 * 1024 * 1024


def _reject(obj: Any, message: str) -> None:
    raise BackupValidationError(message)


def _check_string(value: str, name: str = "string") -> None:
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        _reject(value, f"{name} contains lone surrogates or unencodable characters")


def _validate_identifier(name: Any, kind: str) -> None:
    if not isinstance(name, str):
        _reject(name, f"{kind} identifier must be a string, got {type(name).__name__}")
    _check_string(name, f"{kind} identifier")
    if not _IDENTIFIER_RE.fullmatch(name):
        _reject(name, f"invalid {kind} identifier: {name!r}")


def encode_value(value: Any) -> Any:
    """Encode an allowed scalar value into its document representation."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            _reject(value, "non-finite float is not allowed")
        return value
    if isinstance(value, str):
        _check_string(value, "string value")
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            _reject(value, "non-finite Decimal is not allowed")
        return {"$type": "decimal", "value": str(value)}
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            _reject(value, "naive datetime is not allowed")
        return {"$type": "datetime", "value": value.isoformat()}
    _reject(value, f"unsupported scalar type: {type(value).__name__}")


def decode_value(value: Any) -> Any:
    """Decode a document scalar value into a native Python value."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        _check_string(value, "string value")
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            _reject(value, "non-finite float in document")
        return value
    if isinstance(value, dict):
        for k in value:
            if not isinstance(k, str):
                _reject(k, f"tagged key must be a string, got {type(k).__name__}")
        if set(value) != {"$type", "value"}:
            _reject(value, "unknown or malformed tagged scalar")
        tag = value.get("$type")
        raw = value.get("value")
        if not isinstance(tag, str) or not isinstance(raw, str):
            _reject(value, "tagged $type and value must be strings")
        _check_string(tag, "tag")
        _check_string(raw, "tagged value")
        if tag == "decimal":
            try:
                dec = Decimal(raw)
            except InvalidOperation:
                _reject(value, "invalid decimal string")
            if not dec.is_finite():
                _reject(value, "non-finite decimal string")
            return dec
        if tag == "datetime":
            try:
                dt = datetime.fromisoformat(raw)
            except (ValueError, TypeError):
                _reject(value, "invalid datetime string")
            if dt.tzinfo is None or dt.utcoffset() is None:
                _reject(value, "datetime must include timezone offset")
            return dt
        _reject(value, f"unknown tag: {tag}")
    _reject(value, f"unsupported document value: {type(value).__name__}")


def _canonical_json(document: Dict[str, Any]) -> bytes:
    try:
        text = json.dumps(
            document,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
        return text.encode("utf-8")
    except (TypeError, ValueError) as exc:
        _reject(document, f"cannot canonicalize document: {exc}")


def _digest(document: Dict[str, Any]) -> str:
    return sha256(_canonical_json(document)).hexdigest()


def _validate_expected_columns(expected_table_columns: Dict[str, List[str]]) -> Dict[str, List[str]]:
    if not isinstance(expected_table_columns, dict):
        _reject(None, "expected_table_columns must be an object")
    for tname in expected_table_columns:
        _validate_identifier(tname, "table")
    expected_clean: Dict[str, List[str]] = {}
    for tname, cols in expected_table_columns.items():
        if not isinstance(cols, list):
            _reject(cols, f"{tname}: columns must be a list")
        for c in cols:
            _validate_identifier(c, "column")
        if len(set(cols)) != len(cols):
            _reject(cols, f"{tname}: duplicate columns")
        expected_clean[tname] = list(cols)
    return expected_clean


def build_document(
    *,
    schema_version: str,
    table_columns: Dict[str, List[str]],
    tables: Dict[str, List[Dict[str, Any]]],
    created_at: datetime,
) -> Dict[str, Any]:
    """Encode native tables into a backup document with digest."""
    if not isinstance(schema_version, str) or not schema_version:
        _reject(schema_version, "schema_version must be a nonempty string")
    _check_string(schema_version, "schema_version")
    if not isinstance(created_at, datetime):
        _reject(created_at, "created_at must be a datetime")
    if created_at.tzinfo is None or created_at.utcoffset() is None:
        _reject(created_at, "created_at must be timezone-aware")
    if not isinstance(table_columns, dict) or not isinstance(tables, dict):
        _reject(None, "table_columns and tables must be objects")

    for tname in table_columns:
        _validate_identifier(tname, "table")
    for tname in tables:
        _validate_identifier(tname, "table")
    if set(table_columns) != set(tables):
        _reject(None, "table_columns and tables must have identical table names")

    encoded_columns: Dict[str, List[str]] = {}
    encoded_tables: Dict[str, List[Dict[str, Any]]] = {}
    row_counts: Dict[str, int] = {}

    for table_name in sorted(table_columns.keys()):
        columns = table_columns[table_name]
        if not isinstance(columns, list):
            _reject(columns, f"{table_name}: columns must be a list")
        for col in columns:
            _validate_identifier(col, "column")
        if len(set(columns)) != len(columns):
            _reject(columns, f"{table_name}: duplicate column names")

        rows = tables[table_name]
        if not isinstance(rows, list):
            _reject(rows, f"{table_name}: rows must be a list")
        encoded_rows: List[Dict[str, Any]] = []
        columns_set = set(columns)
        for row in rows:
            if not isinstance(row, dict):
                _reject(row, f"{table_name}: row must be an object")
            for col in row:
                _validate_identifier(col, "column")
            if set(row) != columns_set:
                _reject(row, f"{table_name}: row keys do not match columns")
            encoded_rows.append(
                {col: encode_value(row[col]) for col in columns}
            )
        encoded_columns[table_name] = list(columns)
        encoded_tables[table_name] = encoded_rows
        row_counts[table_name] = len(encoded_rows)

    created_at_str = created_at.isoformat()
    body = {
        "format_version": 1,
        "schema_version": schema_version,
        "created_at": created_at_str,
        "table_columns": encoded_columns,
        "row_counts": row_counts,
        "tables": encoded_tables,
    }
    document = {**body, "sha256": _digest(body)}
    return document


def validate_document(
    document: Dict[str, Any],
    *,
    expected_schema_version: str,
    expected_table_columns: Dict[str, List[str]],
) -> Dict[str, List[Dict[str, Any]]]:
    """Validate structure and digest; return decoded tables."""
    if not isinstance(document, dict):
        _reject(document, "document must be an object")
    for k in document:
        if not isinstance(k, str):
            _reject(k, f"document key must be string, got {type(k).__name__}")
    required = {
        "format_version",
        "schema_version",
        "created_at",
        "table_columns",
        "row_counts",
        "tables",
        "sha256",
    }
    if set(document) != required:
        _reject(None, f"document keys must be exactly {sorted(required)}")

    fmt = document["format_version"]
    if fmt is True or fmt is False or not isinstance(fmt, int) or fmt != 1:
        _reject(fmt, "format_version must be integer 1")

    schema = document["schema_version"]
    if not isinstance(schema, str) or not schema:
        _reject(schema, "schema_version must be a nonempty string")
    _check_string(schema, "schema_version")
    if schema != expected_schema_version:
        _reject(schema, "schema_version does not match expected")

    created = document["created_at"]
    if not isinstance(created, str):
        _reject(created, "created_at must be a string")
    _check_string(created, "created_at")
    try:
        dt = datetime.fromisoformat(created)
    except (ValueError, TypeError):
        _reject(created, "created_at is not a valid ISO8601 string")
    if dt.tzinfo is None or dt.utcoffset() is None:
        _reject(created, "created_at must be timezone-aware")

    expected_clean = _validate_expected_columns(expected_table_columns)

    tcols = document["table_columns"]
    if not isinstance(tcols, dict):
        _reject(tcols, "table_columns must be an object")
    for tname in tcols:
        _validate_identifier(tname, "table")
    if set(tcols) != set(expected_clean):
        _reject(None, "table_columns table names do not match expected")
    for tname, cols in tcols.items():
        if not isinstance(cols, list):
            _reject(cols, f"{tname}: columns must be a list")
        for c in cols:
            _validate_identifier(c, "column")
        if len(set(cols)) != len(cols):
            _reject(cols, f"{tname}: duplicate columns")
        if set(cols) != set(expected_clean[tname]):
            _reject(None, f"{tname}: columns differ from expected")

    counts = document["row_counts"]
    if not isinstance(counts, dict):
        _reject(counts, "row_counts must be an object")
    for tname in counts:
        _validate_identifier(tname, "table")
    if set(counts) != set(expected_clean):
        _reject(None, "row_counts table names do not match expected")

    tables_obj = document["tables"]
    if not isinstance(tables_obj, dict):
        _reject(tables_obj, "tables must be an object")
    for tname in tables_obj:
        _validate_identifier(tname, "table")
    if set(tables_obj) != set(expected_clean):
        _reject(None, "tables table names do not match expected")

    decoded_tables: Dict[str, List[Dict[str, Any]]] = {}
    for tname in expected_clean:
        rows = tables_obj[tname]
        if not isinstance(rows, list):
            _reject(rows, f"{tname}: rows must be a list")
        expected_cols = expected_clean[tname]
        expected_cols_set = set(expected_cols)
        decoded_rows: List[Dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                _reject(row, f"{tname}: row must be an object")
            for c in row:
                _validate_identifier(c, "column")
            if set(row) != expected_cols_set:
                _reject(row, f"{tname}: row keys differ from expected")
            decoded_rows.append({c: decode_value(row[c]) for c in expected_cols})
        decoded_tables[tname] = decoded_rows
        cnt = counts[tname]
        if cnt is True or cnt is False or not isinstance(cnt, int) or cnt < 0:
            _reject(cnt, f"{tname}: row count must be nonnegative integer")
        if cnt != len(decoded_rows):
            _reject(None, f"{tname}: row count mismatch")

    body = {k: document[k] for k in required - {"sha256"}}
    expected_digest = document["sha256"]
    if not isinstance(expected_digest, str) or len(expected_digest) != 64:
        _reject(expected_digest, "sha256 must be 64 hex chars")
    try:
        int(expected_digest, 16)
    except ValueError:
        _reject(expected_digest, "sha256 must be hexadecimal")
    if expected_digest.lower() != expected_digest:
        _reject(expected_digest, "sha256 must be lowercase")
    if _digest(body) != expected_digest:
        _reject(None, "sha256 digest mismatch")

    return decoded_tables


def serialize_document(document: Dict[str, Any]) -> bytes:
    """Return canonical bytes for a validated document."""
    if not isinstance(document, dict):
        _reject(document, "document must be an object")
    schema_v = document.get("schema_version")
    if not isinstance(schema_v, str) or not schema_v:
        _reject(schema_v, "schema_version must be a nonempty string")
    tcols = document.get("table_columns")
    if not isinstance(tcols, dict):
        _reject(tcols, "table_columns must be an object")
    validate_document(
        document,
        expected_schema_version=schema_v,
        expected_table_columns=tcols,
    )
    return _canonical_json(document)


def parse_document(
    raw: Any,
    *,
    expected_schema_version: str,
    expected_table_columns: Dict[str, List[str]],
) -> Dict[str, List[Dict[str, Any]]]:
    """Parse JSON bytes/str, reject duplicates, then validate."""
    if isinstance(raw, str):
        try:
            data = raw.encode("utf-8")
        except UnicodeEncodeError:
            _reject(None, "raw string contains lone surrogates or unencodable characters")
    elif isinstance(raw, (bytes, bytearray)):
        data = bytes(raw)
    else:
        _reject(raw, "raw must be str or bytes")

    if len(data) > _MAX_DOCUMENT_BYTES:
        _reject(None, "document exceeds 16 MiB")

    def object_hook(pairs: List[tuple]) -> Dict[str, Any]:
        seen = set()
        for k, _ in pairs:
            if k in seen:
                _reject(None, f"duplicate JSON key: {k}")
            seen.add(k)
        return dict(pairs)

    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        _reject(None, "raw is not valid UTF-8")

    try:
        parsed = json.loads(
            text,
            object_pairs_hook=object_hook,
            parse_constant=lambda c: _reject(c, f"non-finite number: {c}"),
        )
    except json.JSONDecodeError as exc:
        _reject(None, f"invalid JSON: {exc}")

    return validate_document(
        parsed,
        expected_schema_version=expected_schema_version,
        expected_table_columns=expected_table_columns,
    )
