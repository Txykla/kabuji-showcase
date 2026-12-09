"""Daily Drive reconciliation using the capital journal's existing CSV rules."""
from datetime import datetime, timezone
from hashlib import sha256
from urllib.parse import urlencode
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from app.capital_drive_database import capital_drive_sync_lock, drive_source
from app.database import SessionLocal
from app.services.beta_ownership import static_pool_guard
from app.services.capital_ledger import latest_snapshot, utc
from app.services.cash_flow_csv import parse_csv, review_csv, stage_csv_entries
from app.services.drive_csv import DriveCsvError, open_drive_client, parse_drive_link

DRIVE_ERRORS = {
    'invalid_link': 'เปิดไฟล์ .csv ใน Google Drive แล้วเลือก แชร์ → คัดลอกลิงก์',
    'drive_link_access': 'ดาวน์โหลดจากลิงก์นี้ไม่ได้ ตรวจสิทธิ์ใน Drive หรือนำเข้า CSV จากเครื่อง',
    'drive_reader_setup': 'ดาวน์โหลดจากลิงก์นี้ไม่ได้ และบัญชีบริการ Drive ใช้งานไม่ได้ คุณนำเข้า CSV จากเครื่องได้',
    'drive_access': 'บัญชีบริการดาวน์โหลดไฟล์นี้ไม่ได้ ตรวจสิทธิ์ Viewer ใน Drive หรือนำเข้า CSV จากเครื่อง',
    'drive_unavailable': 'ติดต่อ Google Drive ไม่สำเร็จ กดซิงก์ทันทีเพื่อลองอีกครั้งได้',
    'not_csv': 'ใช้ลิงก์ของไฟล์ .csv หากใช้ Google Sheets ให้ดาวน์โหลดเป็น CSV แล้วอัปโหลดไฟล์ไปที่ Drive',
    'file_too_large': 'ไฟล์ CSV ต้องมีขนาดไม่เกิน 256 KB',
    'file_changed': 'ไฟล์เปลี่ยนระหว่างดาวน์โหลด ระบบจะตรวจใหม่ในรอบถัดไป',
    'history_changed': 'พบรายการที่เคยซิงก์และไม่มี reference ถูกแก้หรือลบ กรุณาคืนแถวเดิมแล้วเพิ่มรายการใหม่',
    'concurrent_import': 'สมุดเงินต้นเปลี่ยนระหว่างซิงก์ ระบบจะตรวจใหม่ในรอบถัดไป',
}


def drive_status(source, snapshot):
    if source is None:
        return {'status': 'not_initialized'}
    if not source.file_id:
        return {'status': 'not_linked'}
    if snapshot is None or source.account_id != snapshot.account_id:
        return {'status': 'account_changed'}
    link = f'https://drive.google.com/file/d/{source.file_id}/view'
    if source.resource_key:
        link += '?' + urlencode({'resourcekey': source.resource_key})
    result = source.result or {'status': 'waiting'}
    reason = result.get('reason')
    if reason == 'drive_credentials':
        # Earlier releases saved this error before attempting to read the link.
        result = {'status': 'waiting'}
    elif reason in DRIVE_ERRORS:
        result = {**result, 'message': DRIVE_ERRORS[reason]}
    return {
        **result, 'link': link,
        'last_checked_at': utc(source.last_checked_at).isoformat() if source.last_checked_at else None,
        'last_synced_at': utc(source.last_synced_at).isoformat() if source.last_synced_at else None,
    }


def save_drive_source(db, snapshot, link):
    try:
        file_id, resource_key = parse_drive_link(link) if link else (None, None)
    except DriveCsvError as exc:
        raise HTTPException(422, DRIVE_ERRORS[exc.code]) from None
    source = drive_source(db, lock=True)
    if source is None:
        raise HTTPException(503, 'ยังไม่ได้เปิดระบบซิงก์ Google Drive บนเซิร์ฟเวอร์')
    same_file = source.file_id == file_id and source.account_id == snapshot.account_id
    if not same_file or source.resource_key != resource_key:
        source.file_id = file_id
        source.resource_key = resource_key
        source.account_id = snapshot.account_id if file_id else None
        source.binding_id = str(uuid4()) if file_id else None
        source.last_checked_at = source.result = None
        if not same_file:
            source.file_version = source.content_digest = source.unreferenced_keys = None
            source.last_synced_at = None
        db.commit()
    return drive_status(source, snapshot)


def failure(code, detail=None):
    message = detail if isinstance(detail, str) else DRIVE_ERRORS.get(code, 'ตรวจ CSV ไม่สำเร็จ กรุณาแก้ไฟล์แล้วตรวจรอบถัดไป')
    result = {'status': 'error', 'reason': code, 'message': message}
    if isinstance(detail, dict):
        result['errors'] = detail.get('errors', [])[:20]
    return result


def sync_drive_cash_flows(*, expected_binding_id=None, due_since=None, client_factory=None):
    """Save validated new funding rows and the verified Drive revision together."""
    with capital_drive_sync_lock() as acquired:
        if not acquired:
            return {'status': 'sync_in_progress'}
        return _sync_drive_cash_flows(expected_binding_id, due_since, client_factory or open_drive_client)


def _sync_drive_cash_flows(expected_binding_id, due_since, client_factory):
    db = SessionLocal()
    with static_pool_guard(db), db:
        source = drive_source(db)
        snapshot = latest_snapshot(db) if source and source.file_id else None
        status = drive_status(source, snapshot)['status']
        if status in ('not_initialized', 'not_linked', 'account_changed'):
            return {'status': status}
        if expected_binding_id is not None and source.binding_id != expected_binding_id:
            return {'status': 'source_changed'}
        if due_since is not None and source.last_checked_at and utc(source.last_checked_at) >= due_since:
            return {'status': 'already_checked'}
        # Release the journal session before contacting Google. Recheck the link before saving.
        file_id, resource_key = source.file_id, source.resource_key
        binding_id, version = source.binding_id, source.file_version
        previous_digest = source.content_digest
        unreferenced = set(source.unreferenced_keys or [])

    next_version = digest = rows = None
    result = {'status': 'unchanged'}
    try:
        with client_factory(resource_key=resource_key) as client:
            update = client.read_update(file_id, version)
        if update is not None:
            next_version, body = update
            digest = sha256(body).hexdigest()
            if digest != previous_digest:
                rows = parse_csv(body)
                row_keys = {row.key for row in rows if not row.has_reference}
                if unreferenced - row_keys:
                    raise DriveCsvError('history_changed')
                unreferenced = row_keys
    except DriveCsvError as exc:
        result = failure(exc.code)
    except HTTPException as exc:
        result = failure('invalid_csv', exc.detail)

    prepared_result = result
    for attempt in range(3):
        result = prepared_result
        db = SessionLocal()
        with static_pool_guard(db), db:
            source = drive_source(db, lock=True)
            if (source is None or source.binding_id != binding_id
                    or source.file_version != version or source.content_digest != previous_digest):
                return {'status': 'source_changed'}
            snapshot = latest_snapshot(db)
            if snapshot is None or snapshot.account_id != source.account_id:
                return {'status': 'account_changed'}
            checked_at = datetime.now(timezone.utc)
            if result['status'] != 'error' and rows is not None:
                try:
                    preview, new_rows = review_csv(db, snapshot, rows, reject_legacy_matches=True)
                    stage_csv_entries(db, snapshot, new_rows)
                    result = {'status': 'synced', 'counts': preview['counts']}
                except HTTPException as exc:
                    result = failure('csv_conflict', exc.detail)

            source.last_checked_at = checked_at
            source.result = result
            if (result['status'] != 'error' and next_version is not None
                    and (next_version != version or digest != previous_digest)):
                source.file_version, source.content_digest = next_version, digest
                source.unreferenced_keys = sorted(unreferenced)
                source.last_synced_at = checked_at
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                if attempt == 1:
                    prepared_result = failure('concurrent_import')
                continue
            # Only operational counts and error codes leave the database for service logs.
            return {key: result[key] for key in ('status', 'counts', 'reason') if key in result}
    return {'status': 'error', 'reason': 'concurrent_import'}
