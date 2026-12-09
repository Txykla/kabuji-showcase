"""Read a stored CSV with a Drive share link or a Viewer service account."""
from contextlib import contextmanager
from dataclasses import dataclass
from email.message import Message
from hashlib import md5
import os
import re
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account
from requests import RequestException, Session

from app.services.cash_flow_csv import MAX_CSV_BYTES

FILE_ID = re.compile(r'[A-Za-z0-9_-]{10,128}')
FILE_PATH = re.compile(r'/file/(?:u/\d+/)?d/([A-Za-z0-9_-]{10,128})(?:/view|/preview)?/?')
RESOURCE_KEY = re.compile(r'[A-Za-z0-9_-]{1,128}')
DRIVE_API = 'https://www.googleapis.com/drive/v3/files/'
DRIVE_SCOPE = 'https://www.googleapis.com/auth/drive.readonly'
SHARED_DOWNLOAD_URL = 'https://drive.google.com/uc'
DOWNLOAD_PATHS = {('drive.google.com', '/uc'), ('drive.usercontent.google.com', '/download')}
CSV_MIME = {
    'text/csv', 'text/plain', 'text/comma-separated-values',
    'application/vnd.ms-excel', 'application/octet-stream',
}


class DriveCsvError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def parse_drive_link(link):
    try:
        url = urlsplit(link.strip())
    except ValueError:
        raise DriveCsvError('invalid_link') from None
    if url.scheme == 'https' and url.netloc.lower() == 'docs.google.com' and url.path.startswith('/spreadsheets/'):
        raise DriveCsvError('not_csv')
    if url.scheme != 'https' or url.netloc.lower() != 'drive.google.com':
        raise DriveCsvError('invalid_link')
    query = parse_qs(url.query, keep_blank_values=True)
    match = FILE_PATH.fullmatch(url.path)
    ids = [match[1]] if match else []
    if url.path in ('/open', '/uc'):
        ids = query.get('id', [])
    keys = query.get('resourcekey', [])
    if len(ids) != 1 or not FILE_ID.fullmatch(ids[0]):
        raise DriveCsvError('invalid_link')
    if keys and (len(keys) != 1 or not RESOURCE_KEY.fullmatch(keys[0])):
        raise DriveCsvError('invalid_link')
    return ids[0], keys[0] if keys else None


def read_csv_body(response):
    body = bytearray()
    for chunk in response.iter_content(chunk_size=8192):
        if len(body) + len(chunk) > MAX_CSV_BYTES:
            raise DriveCsvError('file_too_large')
        body.extend(chunk)
    return body


@dataclass(frozen=True)
class DriveRevision:
    version: str
    size: int
    checksum: str | None


class DriveCsvClient:
    def __init__(self, session, *, resource_key=None):
        self.session = session
        self.resource_key = resource_key

    @contextmanager
    def get(self, file_id, **params):
        if not FILE_ID.fullmatch(file_id):
            raise DriveCsvError('invalid_link')
        headers = {'X-Goog-Drive-Resource-Keys': f'{file_id}/{self.resource_key}'} if self.resource_key else {}
        try:
            with self.session.get(DRIVE_API + file_id, params={'supportsAllDrives': 'true', **params},
                                  headers=headers, timeout=20, allow_redirects=False, stream=True) as response:
                if response.status_code in (401, 403, 404):
                    raise DriveCsvError('drive_access')
                if response.status_code != 200:
                    raise DriveCsvError('drive_unavailable')
                yield response
        except (RequestException, GoogleAuthError, OSError):
            raise DriveCsvError('drive_unavailable') from None

    def revision(self, file_id):
        fields = 'id,name,mimeType,version,size,md5Checksum,trashed,capabilities(canDownload)'
        with self.get(file_id, fields=fields) as response:
            try:
                data = response.json()
            except ValueError:
                raise DriveCsvError('drive_unavailable') from None
        if not isinstance(data, dict) or data.get('id') != file_id:
            raise DriveCsvError('drive_unavailable')
        capabilities = data.get('capabilities')
        if data.get('trashed') or not isinstance(capabilities, dict) or capabilities.get('canDownload') is not True:
            raise DriveCsvError('drive_access')
        mime_type = str(data.get('mimeType', '')).partition(';')[0].strip().lower()
        if not str(data.get('name', '')).lower().endswith('.csv') or mime_type not in CSV_MIME:
            raise DriveCsvError('not_csv')
        version, size = str(data.get('version', '')), str(data.get('size', ''))
        if not re.fullmatch(r'[0-9]{1,32}', version) or not re.fullmatch(r'[0-9]{1,20}', size):
            raise DriveCsvError('drive_unavailable')
        size = int(size)
        if size > MAX_CSV_BYTES:
            raise DriveCsvError('file_too_large')
        return DriveRevision(version, size, data.get('md5Checksum'))

    def download(self, file_id, revision):
        with self.get(file_id, alt='media') as response:
            body = read_csv_body(response)
        if len(body) != revision.size or (revision.checksum and md5(body, usedforsecurity=False).hexdigest() != revision.checksum):
            raise DriveCsvError('file_changed')
        return body

    def read_update(self, file_id, previous_version):
        revision = self.revision(file_id)
        if revision.version == previous_version:
            return None
        body = self.download(file_id, revision)
        if self.revision(file_id) != revision:
            raise DriveCsvError('file_changed')
        return revision.version, body


class SharedDriveCsvClient:
    def __init__(self, session, *, resource_key=None):
        self.session = session
        self.resource_key = resource_key

    def read_update(self, file_id, _previous_version):
        if not FILE_ID.fullmatch(file_id):
            raise DriveCsvError('invalid_link')
        query = {'export': 'download', 'id': file_id}
        if self.resource_key:
            query['resourcekey'] = self.resource_key
        url = f'{SHARED_DOWNLOAD_URL}?{urlencode(query)}'
        try:
            for _ in range(4):
                with self.session.get(url, allow_redirects=False, timeout=(5, 15), stream=True) as response:
                    if response.is_redirect:
                        url = urljoin(url, response.headers['Location'])
                        target = urlsplit(url)
                        if target.scheme == 'https' and target.netloc == 'accounts.google.com':
                            raise DriveCsvError('drive_link_access')
                        if target.scheme != 'https' or (target.netloc, target.path) not in DOWNLOAD_PATHS:
                            raise DriveCsvError('drive_unavailable')
                        continue
                    if response.status_code in (401, 403, 404, 410):
                        raise DriveCsvError('drive_link_access')
                    if response.status_code != 200:
                        raise DriveCsvError('drive_unavailable')
                    mime = response.headers.get('Content-Type', '').partition(';')[0].strip().lower()
                    headers = Message()
                    headers['Content-Disposition'] = response.headers.get('Content-Disposition', '')
                    filename = headers.get_filename('')
                    if mime == 'text/html' and not filename:
                        raise DriveCsvError('drive_link_access')
                    if mime not in CSV_MIME or not filename.lower().endswith('.csv'):
                        raise DriveCsvError('not_csv')
                    # Shared downloads expose no stable Drive version. Compare the bounded body in the journal.
                    return 'shared', read_csv_body(response)
        except (RequestException, OSError, ValueError):
            raise DriveCsvError('drive_unavailable') from None
        raise DriveCsvError('drive_unavailable')


@contextmanager
def open_drive_client(*, resource_key=None):
    credential_file = os.getenv('CAPITAL_DRIVE_CREDENTIALS_FILE', '')
    if credential_file:
        try:
            credentials = service_account.Credentials.from_service_account_file(credential_file, scopes=[DRIVE_SCOPE])
        except (ValueError, GoogleAuthError, OSError):
            # A file that is already downloadable by link can still be synced.
            pass
        else:
            with AuthorizedSession(credentials, refresh_timeout=15) as session:
                yield DriveCsvClient(session, resource_key=resource_key)
            return
    with Session() as session:
        # Shared links use anonymous requests even on hosts with a .netrc file.
        session.auth = lambda request: request
        try:
            yield SharedDriveCsvClient(session, resource_key=resource_key)
        except DriveCsvError as exc:
            if credential_file and exc.code == 'drive_link_access':
                raise DriveCsvError('drive_reader_setup') from None
            raise
