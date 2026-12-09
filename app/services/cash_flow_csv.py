"""Parse and reconcile a CSV batch against the existing capital journal."""
import csv
import io
import json
import re
from base64 import urlsafe_b64encode
from dataclasses import dataclass
from datetime import date, datetime, time
from hashlib import sha256
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import ValidationError

from app.database import AccountCashFlow
from app.schemas.cash_flows import CashFlowFields
from app.services.capital_ledger import new_cash_flow, utc

CSV_COLUMNS = ('occurred_at', 'kind', 'currency', 'amount', 'fx_rate', 'note', 'reference')
CSV_TEMPLATE = ('\ufeff' + ','.join(CSV_COLUMNS) + '\r\n').encode('utf-8')
MAX_CSV_BYTES = 256 * 1024
MAX_CSV_ROWS = 500
BANGKOK = ZoneInfo('Asia/Bangkok')
DATE_ONLY = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
DECIMAL = re.compile(r'[0-9]+(?:\.[0-9]+)?')
FIELD_ERRORS = {
    'occurred_at': 'ระบุวันที่จริงแบบ YYYY-MM-DD หรือ ISO 8601 พร้อมเขตเวลา และวันที่ต้องไม่อยู่ในอนาคต',
    'kind': 'ใช้ deposit สำหรับฝาก หรือ withdrawal สำหรับถอน',
    'currency': 'ใช้ THB หรือ USD',
    'amount': 'ระบุจำนวนเงินบวก ทศนิยมไม่เกิน 2 ตำแหน่ง และไม่ใส่ตัวคั่นหลักพัน',
    'fx_rate': 'เว้นว่างได้ หรือระบุ FX เป็นจำนวนบวก ทศนิยมไม่เกิน 8 ตำแหน่ง',
    'note': 'หมายเหตุยาวได้สูงสุด 250 ตัวอักษร',
    'reference': 'เลขอ้างอิงยาวได้สูงสุด 120 ตัวอักษร',
}


@dataclass(frozen=True)
class CsvCashFlow:
    line: int
    key: str
    has_reference: bool
    fields: CashFlowFields


def fingerprint(fields):
    return (
        utc(fields.occurred_at).isoformat(), fields.kind, fields.currency,
        format(fields.amount.normalize(), 'f'),
        format(fields.fx_rate.normalize(), 'f') if fields.fx_rate is not None else None,
        (fields.note or '').strip() or None,
    )


def parse_fields(values):
    reference = values.pop('reference')
    if len(reference) > 120:
        return None, 'reference'
    for key in ('amount', 'fx_rate'):
        if values[key] and not DECIMAL.fullmatch(values[key]):
            return None, key
    values['note'] = values['note'] or None
    values['fx_rate'] = values['fx_rate'] or None
    raw_date = values['occurred_at']
    try:
        if DATE_ONLY.fullmatch(raw_date):
            values['occurred_at'] = datetime.combine(date.fromisoformat(raw_date), time.min, BANGKOK)
        else:
            values['occurred_at'] = datetime.fromisoformat(raw_date)
    except ValueError:
        return None, 'occurred_at'
    try:
        fields = CashFlowFields.model_validate(values)
    except ValidationError as exc:
        return None, exc.errors()[0]['loc'][0]
    except OverflowError:
        return None, 'occurred_at'
    return (fields, reference), None


def parse_csv(body):
    try:
        decoded = body.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise HTTPException(422, 'บันทึกไฟล์เป็น CSV UTF-8 แล้วลองอีกครั้ง') from None
    if '\x00' in decoded:
        raise HTTPException(422, 'บันทึกไฟล์เป็น CSV UTF-8 แล้วลองอีกครั้ง')

    reader = csv.reader(io.StringIO(decoded, newline=''), strict=True)
    line = 1
    try:
        columns = [column.strip() for column in next(reader, [])]
        if len(columns) != len(CSV_COLUMNS) or set(columns) != set(CSV_COLUMNS):
            raise HTTPException(422, 'หัวคอลัมน์ CSV ไม่ตรงกับเทมเพลต กรุณาดาวน์โหลดเทมเพลตใหม่')
        rows, errors = [], []
        while True:
            line = reader.line_num + 1
            cells = next(reader, None)
            if cells is None:
                break
            if not any(cell.strip() for cell in cells):
                continue
            if len(rows) + len(errors) >= MAX_CSV_ROWS:
                raise HTTPException(422, 'นำเข้าได้สูงสุด 500 รายการต่อไฟล์')
            if len(cells) != len(columns):
                errors.append({'row': line, 'message': 'จำนวนคอลัมน์ไม่ตรงกับเทมเพลต CSV'})
                continue
            parsed, invalid = parse_fields(dict(zip(columns, (cell.strip() for cell in cells))))
            if invalid:
                errors.append({'row': line, 'field': invalid, 'message': FIELD_ERRORS[invalid]})
                continue
            fields, reference = parsed
            signature = reference or json.dumps(fingerprint(fields), ensure_ascii=False)
            digest = urlsafe_b64encode(sha256(signature.encode('utf-8')).digest()).decode('ascii').rstrip('=')
            prefix = 'csv_ref_' if reference else 'csv_row_'
            rows.append(CsvCashFlow(line, prefix + digest, bool(reference), fields))
    except csv.Error:
        raise HTTPException(422, {'errors': [{'row': line, 'message': 'รูปแบบ CSV ไม่ถูกต้อง'}]}) from None
    if errors:
        raise HTTPException(422, {'errors': errors})
    if not rows:
        raise HTTPException(422, 'ยังไม่มีรายการในไฟล์ CSV')
    return rows


def review_csv(db, snapshot, rows, *, reject_legacy_matches=False):
    journal = db.query(AccountCashFlow).filter_by(account_id=snapshot.account_id)
    by_key = {row.idempotency_key: row for row in journal.filter(
        AccountCashFlow.idempotency_key.in_({row.key for row in rows})
    )}
    # Rows without a source reference also catch exact matches to older manual entries.
    timestamps = {row.fields.occurred_at for row in rows if reject_legacy_matches or not row.has_reference}
    by_fields = {}
    legacy_fields = set()
    if timestamps:
        for row in journal.filter(AccountCashFlow.occurred_at.in_(timestamps)):
            signature = fingerprint(row)
            if signature not in by_fields or row.voided_at is None:
                by_fields[signature] = row
            if reject_legacy_matches and not row.idempotency_key.startswith('csv_ref_'):
                legacy_fields.add(signature)

    referenced_fields = {fingerprint(row.fields) for row in rows if row.has_reference}
    snapshot_time = utc(snapshot.recorded_at)
    counts = {'new': 0, 'duplicate': 0, 'voided': 0, 'pending': 0}
    seen, new_rows, preview, conflicts = {}, [], [], []
    for row in rows:
        fields = row.fields
        signature = fingerprint(fields)
        existing = by_key.get(row.key)
        previous = seen.get(row.key)
        if ((existing is not None and fingerprint(existing) != signature)
                or (previous is not None and previous != signature)):
            conflicts.append({'row': row.line, 'field': 'reference',
                              'message': 'เลขอ้างอิงนี้ถูกใช้กับข้อมูลรายการอื่นแล้ว'})
            continue
        if existing is None and not row.has_reference:
            existing = by_fields.get(signature)
        if existing is None and row.has_reference and signature in legacy_fields:
            conflicts.append({'row': row.line, 'field': 'reference',
                              'message': 'ข้อมูลตรงกับรายการเดิมที่มีเลขอ้างอิงต่างกัน กรุณาตรวจในสมุดเงินต้นก่อนซิงก์'})
            continue

        pending = False
        if existing is not None:
            status = 'voided' if existing.voided_at is not None else 'duplicate'
        elif previous is not None or (not row.has_reference and signature in referenced_fields):
            status = 'duplicate'
        else:
            status = 'new'
            pending = fields.occurred_at > snapshot_time
            counts['pending'] += int(pending)
            new_rows.append(row)
        seen[row.key] = signature
        counts[status] += 1
        preview.append({'row': row.line, 'status': status, 'pending': pending, **fields.model_dump(mode='json')})

    if conflicts:
        raise HTTPException(409, {'errors': conflicts})
    return {'snapshot_id': snapshot.id, 'counts': counts, 'rows': preview}, new_rows


def stage_csv_entries(db, snapshot, rows):
    # The same key order avoids conflicting lock order with manual CSV uploads.
    db.add_all(new_cash_flow(snapshot.account_id, row.key, row.fields)
               for row in sorted(rows, key=lambda row: row.key))
