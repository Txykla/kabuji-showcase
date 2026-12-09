"""Human-only funding journal; writes require a live action-scoped credential."""
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth import verify_human_auth, verify_owner_read_or_human_auth
from app.capital_drive_database import drive_source
from app.database import AccountCashFlow, PortfolioSnapshot, SessionLocal
from app.schemas.cash_flows import CashFlowCreate, DriveSourceUpdate, DriveSyncRequest, SnapshotReference
from app.services.beta_ownership import static_pool_guard
from app.services.capital_drive import DRIVE_ERRORS, drive_status, save_drive_source, sync_drive_cash_flows
from app.services.capital_ledger import capital_report, entry_json, latest_snapshot, new_cash_flow, utc
from app.services.cash_flow_csv import CSV_TEMPLATE, MAX_CSV_BYTES, parse_csv, review_csv, stage_csv_entries
from app.services.owner_auth import authenticate_owner_session_required

router = APIRouter(prefix='/api/v1/trade/cash-flows', tags=['Account Funding'])


def get_db():
    with SessionLocal() as db:
        yield db


def verify_cash_flow_preview_auth(request: Request):
    """Read-only owner POST to preview a private file with CSRF and origin checks."""
    db = SessionLocal()
    with static_pool_guard(db), db:
        authenticate_owner_session_required(db, request, require_csrf_and_origin=True)


async def read_csv_upload(request: Request):
    if request.headers.get('content-type', '').partition(';')[0].strip().lower() != 'text/csv':
        raise HTTPException(415, 'กรุณาเลือกไฟล์ CSV')
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_CSV_BYTES:
            raise HTTPException(413, 'ไฟล์ CSV ต้องมีขนาดไม่เกิน 256 KB')
        body.extend(chunk)
    return parse_csv(body)


def account_snapshot(db, snapshot_id):
    current = latest_snapshot(db)
    referenced = db.get(PortfolioSnapshot, snapshot_id)
    if current is None or referenced is None or current.account_id != referenced.account_id:
        raise HTTPException(status_code=409, detail='บัญชีหรือข้อมูลอ้างอิงเปลี่ยนแล้ว กรุณาโหลดข้อมูลใหม่')
    return current


def same_request(row, payload):
    return (row.kind == payload.kind and row.currency == payload.currency and row.amount == payload.amount
            and row.fx_rate == payload.fx_rate and utc(row.occurred_at) == payload.occurred_at
            and row.note == (payload.note.strip() or None if payload.note is not None else None))


@router.get('', dependencies=[Depends(verify_owner_read_or_human_auth)])
def get_cash_flows(response: Response, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0), db: Session = Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    return capital_report(db, limit=limit, offset=offset)


@router.get('/template.csv', dependencies=[Depends(verify_owner_read_or_human_auth)])
def download_cash_flow_template():
    return Response(CSV_TEMPLATE, media_type='text/csv', headers={
        'Cache-Control': 'no-store',
        'Content-Disposition': 'attachment; filename="kabuji-capital-template.csv"',
    })


@router.get('/drive', dependencies=[Depends(verify_owner_read_or_human_auth)])
def get_drive_link(response: Response, db: Session = Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    return drive_status(drive_source(db), latest_snapshot(db))


@router.put('/drive', dependencies=[Depends(verify_human_auth)])
def update_drive_link(payload: DriveSourceUpdate, response: Response, db: Session = Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    return save_drive_source(db, account_snapshot(db, payload.snapshot_id), payload.link)


@router.post('/drive/sync', dependencies=[Depends(verify_human_auth)])
def sync_drive_link(payload: DriveSyncRequest, response: Response):
    response.headers['Cache-Control'] = 'no-store'
    changed = 'ลิงก์หรือบัญชีเปลี่ยนแล้ว กรุณาโหลดข้อมูลใหม่'
    try:
        with SessionLocal() as db:
            snapshot = account_snapshot(db, payload.snapshot_id)
            source = drive_source(db)
            if drive_status(source, snapshot).get('link') != payload.link:
                raise HTTPException(409, changed)
            binding_id = source.binding_id

        result = sync_drive_cash_flows(expected_binding_id=binding_id)
        if result['status'] == 'sync_in_progress':
            raise HTTPException(409, 'กำลังซิงก์ Google Drive อยู่ กรุณารอสักครู่แล้วโหลดสถานะใหม่')
        if result['status'] in ('not_initialized', 'not_linked', 'account_changed', 'source_changed'):
            raise HTTPException(409, changed)
        with SessionLocal() as db:
            source = drive_source(db)
            snapshot = account_snapshot(db, payload.snapshot_id)
            if source is None or source.binding_id != binding_id or source.account_id != snapshot.account_id:
                raise HTTPException(409, changed)
            status = drive_status(source, snapshot)
            if result.get('reason') == 'concurrent_import' and status.get('reason') != 'concurrent_import':
                raise HTTPException(409, DRIVE_ERRORS['concurrent_import'])
            return status
    except SQLAlchemyError:
        raise HTTPException(503, 'เชื่อมต่อสมุดเงินต้นเพื่อซิงก์ Drive ไม่สำเร็จ') from None


@router.post('/import/preview', dependencies=[Depends(verify_cash_flow_preview_auth)])
def preview_cash_flow_import(response: Response, snapshot_id: int = Query(gt=0),
                             rows=Depends(read_csv_upload), db: Session = Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    preview, _ = review_csv(db, account_snapshot(db, snapshot_id), rows)
    return preview


@router.post('/import', dependencies=[Depends(verify_human_auth)])
def import_cash_flows(response: Response, snapshot_id: int = Query(gt=0),
                      rows=Depends(read_csv_upload), db: Session = Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    for _ in range(3):
        snapshot = account_snapshot(db, snapshot_id)
        preview, new_rows = review_csv(db, snapshot, rows)
        if not new_rows:
            return {'status': 'success', **preview['counts']}
        stage_csv_entries(db, snapshot, new_rows)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            continue  # Recheck a concurrent import before attempting the remaining batch.
        response.status_code = 201
        return {'status': 'success', **preview['counts']}
    raise HTTPException(409, 'มีการเปลี่ยนแปลงรายการระหว่างนำเข้า กรุณาตรวจไฟล์อีกครั้ง')


@router.post('', dependencies=[Depends(verify_human_auth)])
def create_cash_flow(payload: CashFlowCreate, response: Response, db: Session = Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    snapshot = account_snapshot(db, payload.snapshot_id)
    account_id = snapshot.account_id
    query = lambda: db.query(AccountCashFlow).filter_by(account_id=account_id, idempotency_key=payload.idempotency_key).first()
    row = query()
    if row is None:
        row = new_cash_flow(account_id, payload.idempotency_key, payload)
        db.add(row)
        try:
            db.commit()
            response.status_code = 201
        except IntegrityError:
            db.rollback()
            row = query()
            if row is None:
                raise
    if not same_request(row, payload):
        raise HTTPException(status_code=409, detail='รหัสรายการนี้ถูกใช้กับข้อมูลอื่นแล้ว กรุณาเริ่มรายการใหม่')
    return {'status': 'success', 'entry': entry_json(row, utc(snapshot.recorded_at))}


@router.post('/{entry_id}/void', dependencies=[Depends(verify_human_auth)])
def void_cash_flow(entry_id: str, payload: SnapshotReference, response: Response, db: Session = Depends(get_db)):
    response.headers['Cache-Control'] = 'no-store'
    snapshot = account_snapshot(db, payload.snapshot_id)
    row = db.query(AccountCashFlow).filter_by(id=entry_id, account_id=snapshot.account_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail='ไม่พบรายการในบัญชีนี้')
    if row.voided_at is None:
        row.voided_at = datetime.now(timezone.utc)
        db.commit()
    return {'status': 'success', 'entry': entry_json(row, utc(snapshot.recorded_at))}
