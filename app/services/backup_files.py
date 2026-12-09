"""Secure filesystem publication and loading for backup documents.

Invariants:
- Zero credential exposure and fixed sanitized error diagnostics (from None).
- No database connections, environment variable loading, or application runtime imports.
- Pure stdlib + app.services.backup_format and app.services.backup_schema.
- Atomic publication via os.link (NO REPLACE under races); never os.replace on final destination.
- Preserves existing destination bytes byte-for-byte on publication failure.
- Windows: ctypes private protected DACL at creation using TokenUser SID and optional SYSTEM,
  verified via GetSecurityInfo / GetNamedSecurityInfoW with 64-bit safe signatures.
- POSIX: exclusive 0600 nonfollow file descriptors; caller-preconditioned owner-controlled parent.
- Reject symlinks, junctions, reparse points, non-regular files, and paths with linked components.
- Bounded input (16 MiB maximum document size).
- load_backup returns the FULL validated document dictionary, not decoded rows.
"""

from __future__ import annotations

import ctypes
import json
import os
import secrets
import stat
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from app.services.backup_format import (
    BackupValidationError,
    serialize_document,
    validate_document,
)
from app.services.backup_schema import SUPPORTED_SCHEMA_VERSIONS, table_columns

MAX_DOCUMENT_BYTES: int = 16 * 1024 * 1024


class BackupFileError(ValueError):
    """Raised when a backup file operation fails security, validation, or filesystem guarantees."""


def _validate_supported_document(document: Dict[str, Any]) -> None:
    version = document.get('schema_version')
    if not isinstance(version, str) or version not in SUPPORTED_SCHEMA_VERSIONS:
        raise BackupValidationError('Unsupported backup schema version')
    # A recognized version selects a frozen contract, never the file's own
    # declared columns. Unknown versions and missing/extra columns still fail.
    validate_document(document, expected_schema_version=version,
                      expected_table_columns=table_columns(version))


# --- Windows Win32 ctypes signatures & helpers ---

if sys.platform == "win32":
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    # 64-bit safe kernel32 signatures
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    # 64-bit safe advapi32 signatures
    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.OpenProcessToken.restype = wintypes.BOOL

    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_uint,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL

    advapi32.ConvertSidToStringSidW.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.LPWSTR),
    ]
    advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL

    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.ULONG),
    ]
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = (
        wintypes.BOOL
    )

    advapi32.GetSecurityInfo.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.GetSecurityInfo.restype = wintypes.DWORD

    advapi32.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.c_int,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD

    advapi32.GetSecurityDescriptorControl.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.WORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.GetSecurityDescriptorControl.restype = wintypes.BOOL

    advapi32.GetAclInformation.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.c_int,
    ]
    advapi32.GetAclInformation.restype = wintypes.BOOL

    advapi32.GetAce.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    advapi32.GetAce.restype = wintypes.BOOL

    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(wintypes.ULONG),
    ]
    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.restype = (
        wintypes.BOOL
    )

    class _SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("nLength", wintypes.DWORD),
            ("lpSecurityDescriptor", ctypes.c_void_p),
            ("bInheritHandle", wintypes.BOOL),
        ]

    class _ACL_SIZE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("AceCount", wintypes.DWORD),
            ("AclBytesInUse", wintypes.DWORD),
            ("AclBytesFree", wintypes.DWORD),
        ]

    class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME),
            ("ftLastWriteTime", wintypes.FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE

    kernel32.GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION),
    ]
    kernel32.GetFileInformationByHandle.restype = wintypes.BOOL

    def get_current_user_sid() -> str:
        """Retrieve the current process token user SID as a string."""
        h_proc = kernel32.GetCurrentProcess()
        h_token = wintypes.HANDLE()
        TOKEN_QUERY = 0x0008
        if not advapi32.OpenProcessToken(h_proc, TOKEN_QUERY, ctypes.byref(h_token)):
            raise BackupFileError("Security initialization failed: OpenProcessToken error")
        try:
            TokenUser = 1
            ret_len = wintypes.DWORD()
            advapi32.GetTokenInformation(h_token, TokenUser, None, 0, ctypes.byref(ret_len))
            buf = ctypes.create_string_buffer(ret_len.value)
            if not advapi32.GetTokenInformation(h_token, TokenUser, buf, ret_len.value, ctypes.byref(ret_len)):
                raise BackupFileError("Security initialization failed: GetTokenInformation error")

            class _SID_AND_ATTRIBUTES(ctypes.Structure):
                _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]

            class _TOKEN_USER(ctypes.Structure):
                _fields_ = [("User", _SID_AND_ATTRIBUTES)]

            tu = _TOKEN_USER.from_buffer(buf)
            p_str = wintypes.LPWSTR()
            if not advapi32.ConvertSidToStringSidW(ctypes.c_void_p(tu.User.Sid), ctypes.byref(p_str)):
                raise BackupFileError("Security initialization failed: ConvertSidToStringSidW error")
            sid = p_str.value
            kernel32.LocalFree(p_str)
            return sid
        finally:
            kernel32.CloseHandle(h_token)

    def _verify_dacl_and_owner(
        p_sd: ctypes.c_void_p,
        p_owner: ctypes.c_void_p,
        p_dacl: ctypes.c_void_p,
        expected_user_sid: str,
    ) -> None:
        """Verify that security descriptor has trusted owner and a protected DACL restricting access to expected_user_sid and SYSTEM only."""
        if not p_owner or not p_owner.value:
            raise BackupFileError("Security verification failed: owner pointer is null")

        p_owner_str = wintypes.LPWSTR()
        if not advapi32.ConvertSidToStringSidW(ctypes.c_void_p(p_owner.value), ctypes.byref(p_owner_str)):
            raise BackupFileError("Security verification failed: cannot convert owner SID")
        owner_sid = p_owner_str.value
        kernel32.LocalFree(p_owner_str)

        if owner_sid != expected_user_sid:
            raise BackupFileError("Security verification failed: owner SID does not match current user")

        control = wintypes.WORD()
        rev = wintypes.DWORD()
        if not advapi32.GetSecurityDescriptorControl(p_sd, ctypes.byref(control), ctypes.byref(rev)):
            raise BackupFileError("Security verification failed: GetSecurityDescriptorControl error")

        SE_DACL_PRESENT = 0x0004
        SE_DACL_PROTECTED = 0x1000
        if not (control.value & SE_DACL_PRESENT):
            raise BackupFileError("Security verification failed: DACL is not present")
        if not (control.value & SE_DACL_PROTECTED):
            raise BackupFileError("Security verification failed: DACL is not protected (inheritance enabled)")

        if not p_dacl or not p_dacl.value:
            raise BackupFileError("Security verification failed: DACL pointer is null")

        acl_size = _ACL_SIZE_INFORMATION()
        AclSizeInformation = 2
        if not advapi32.GetAclInformation(p_dacl, ctypes.byref(acl_size), ctypes.sizeof(acl_size), AclSizeInformation):
            raise BackupFileError("Security verification failed: GetAclInformation error")

        if acl_size.AceCount < 1:
            raise BackupFileError("Security verification failed: DACL contains no ACEs")

        allowed_sids = {expected_user_sid, "S-1-5-18"}  # Current user SID and optional SYSTEM SID
        user_access_verified = False

        for i in range(acl_size.AceCount):
            p_ace = ctypes.c_void_p()
            if not advapi32.GetAce(p_dacl, i, ctypes.byref(p_ace)):
                raise BackupFileError("Security verification failed: GetAce error")

            ace_type = ctypes.cast(p_ace, ctypes.POINTER(ctypes.c_ubyte))[0]
            if ace_type != 0:  # ACCESS_ALLOWED_ACE_TYPE = 0
                raise BackupFileError("Security verification failed: DACL contains non-allowed ACE")

            # Offset 4 is Access Mask (DWORD)
            p_mask = ctypes.cast(ctypes.c_void_p(p_ace.value + 4), ctypes.POINTER(wintypes.DWORD))[0]

            # Offset 8 is SidStart
            p_ace_sid = ctypes.c_void_p(p_ace.value + 8)
            p_sid_str = wintypes.LPWSTR()
            if not advapi32.ConvertSidToStringSidW(p_ace_sid, ctypes.byref(p_sid_str)):
                raise BackupFileError("Security verification failed: cannot convert ACE SID")
            sid_str = p_sid_str.value
            kernel32.LocalFree(p_sid_str)

            if sid_str not in allowed_sids:
                raise BackupFileError("Security verification failed: unauthorized SID in DACL")

            if sid_str == expected_user_sid:
                # Require actual read rights
                FILE_GENERIC_READ = 0x00120089
                GENERIC_READ = 0x80000000
                GENERIC_ALL = 0x10000000
                FILE_ALL_ACCESS = 0x001F01FF
                if (
                    (p_mask & FILE_GENERIC_READ == 0)
                    and (p_mask & GENERIC_READ == 0)
                    and (p_mask & GENERIC_ALL == 0)
                    and (p_mask & FILE_ALL_ACCESS != FILE_ALL_ACCESS)
                ):
                    raise BackupFileError("Security verification failed: current user lacks required access mask")
                user_access_verified = True

        if not user_access_verified:
            raise BackupFileError("Security verification failed: current user access not verified in DACL")

    def verify_windows_dacl_handle(h_file: wintypes.HANDLE, expected_user_sid: str) -> None:
        """Verify owner and protected DACL on an open Windows file handle via GetSecurityInfo."""
        SE_FILE_OBJECT = 1
        DACL_SECURITY_INFORMATION = 0x00000004
        OWNER_SECURITY_INFORMATION = 0x00000001
        p_owner = ctypes.c_void_p()
        p_group = ctypes.c_void_p()
        p_dacl = ctypes.c_void_p()
        p_sacl = ctypes.c_void_p()
        p_sd = ctypes.c_void_p()

        ret = advapi32.GetSecurityInfo(
            h_file,
            SE_FILE_OBJECT,
            DACL_SECURITY_INFORMATION | OWNER_SECURITY_INFORMATION,
            ctypes.byref(p_owner),
            ctypes.byref(p_group),
            ctypes.byref(p_dacl),
            ctypes.byref(p_sacl),
            ctypes.byref(p_sd),
        )
        if ret != 0:
            raise BackupFileError("Security verification failed: GetSecurityInfo error")
        try:
            _verify_dacl_and_owner(p_sd, p_owner, p_dacl, expected_user_sid)
        finally:
            kernel32.LocalFree(p_sd)

    def verify_windows_dacl_path(file_path: str, expected_user_sid: str) -> None:
        """Verify owner and protected DACL on a Windows file path via GetNamedSecurityInfoW."""
        SE_FILE_OBJECT = 1
        DACL_SECURITY_INFORMATION = 0x00000004
        OWNER_SECURITY_INFORMATION = 0x00000001
        p_owner = ctypes.c_void_p()
        p_group = ctypes.c_void_p()
        p_dacl = ctypes.c_void_p()
        p_sacl = ctypes.c_void_p()
        p_sd = ctypes.c_void_p()

        ret = advapi32.GetNamedSecurityInfoW(
            file_path,
            SE_FILE_OBJECT,
            DACL_SECURITY_INFORMATION | OWNER_SECURITY_INFORMATION,
            ctypes.byref(p_owner),
            ctypes.byref(p_group),
            ctypes.byref(p_dacl),
            ctypes.byref(p_sacl),
            ctypes.byref(p_sd),
        )
        if ret != 0:
            raise BackupFileError("Security verification failed: GetNamedSecurityInfoW error")
        try:
            _verify_dacl_and_owner(p_sd, p_owner, p_dacl, expected_user_sid)
        finally:
            kernel32.LocalFree(p_sd)

    def verify_windows_parent_directory(parent_path: str, expected_user_sid: str) -> None:
        """Verify that parent directory is owner-controlled with trusted write DACL (fail closed; no modifying ACLs)."""
        SE_FILE_OBJECT = 1
        DACL_SECURITY_INFORMATION = 0x00000004
        OWNER_SECURITY_INFORMATION = 0x00000001
        p_owner = ctypes.c_void_p()
        p_group = ctypes.c_void_p()
        p_dacl = ctypes.c_void_p()
        p_sacl = ctypes.c_void_p()
        p_sd = ctypes.c_void_p()

        ret = advapi32.GetNamedSecurityInfoW(
            parent_path,
            SE_FILE_OBJECT,
            DACL_SECURITY_INFORMATION | OWNER_SECURITY_INFORMATION,
            ctypes.byref(p_owner),
            ctypes.byref(p_group),
            ctypes.byref(p_dacl),
            ctypes.byref(p_sacl),
            ctypes.byref(p_sd),
        )
        if ret != 0:
            raise BackupFileError("Destination parent directory security inspection failed")
        if not p_sd or not p_sd.value:
            raise BackupFileError("Destination parent directory security descriptor is null")
        try:
            if not p_owner or not p_owner.value:
                raise BackupFileError("Destination parent directory owner is null")
            p_owner_str = wintypes.LPWSTR()
            if not advapi32.ConvertSidToStringSidW(ctypes.c_void_p(p_owner.value), ctypes.byref(p_owner_str)):
                raise BackupFileError("Destination parent directory owner inspection failed")
            owner_sid = p_owner_str.value
            kernel32.LocalFree(p_owner_str)

            # Owner must be current user or Administrators (S-1-5-32-544) or SYSTEM (S-1-5-18)
            allowed_owners = {expected_user_sid, "S-1-5-32-544", "S-1-5-18"}
            if owner_sid not in allowed_owners:
                raise BackupFileError("Destination parent directory is not owned by trusted user")

            control = wintypes.WORD()
            rev = wintypes.DWORD()
            if not advapi32.GetSecurityDescriptorControl(p_sd, ctypes.byref(control), ctypes.byref(rev)):
                raise BackupFileError("Destination parent directory security control error")
            SE_DACL_PRESENT = 0x0004
            if not (control.value & SE_DACL_PRESENT) or not p_dacl or not p_dacl.value:
                raise BackupFileError("Destination parent directory has null or missing DACL")

            acl_size = _ACL_SIZE_INFORMATION()
            AclSizeInformation = 2
            if not advapi32.GetAclInformation(p_dacl, ctypes.byref(acl_size), ctypes.sizeof(acl_size), AclSizeInformation):
                raise BackupFileError("Destination parent directory ACL inspection failed")

            if acl_size.AceCount < 1:
                raise BackupFileError("Destination parent directory DACL contains no ACEs")

            # Strict fail-closed whitelist: only current user, SYSTEM, Administrators, and Owner Rights (S-1-3-4)
            # are allowed ANY write/delete/WRITE_DAC/WRITE_OWNER rights.
            trusted_principals = {expected_user_sid, "S-1-5-18", "S-1-5-32-544", "S-1-3-4"}

            UNTRUSTED_WRITE_DELETE_MASK = (
                0x00000002  # FILE_ADD_FILE / FILE_WRITE_DATA
                | 0x00000004  # FILE_ADD_SUBDIRECTORY / FILE_APPEND_DATA
                | 0x00000010  # FILE_WRITE_EA
                | 0x00000040  # FILE_DELETE_CHILD
                | 0x00000100  # FILE_WRITE_ATTRIBUTES
                | 0x00010000  # DELETE
                | 0x00040000  # WRITE_DAC
                | 0x00080000  # WRITE_OWNER
                | 0x40000000  # GENERIC_WRITE
                | 0x10000000  # GENERIC_ALL
            )

            current_user_has_create_rights = False

            for i in range(acl_size.AceCount):
                p_ace = ctypes.c_void_p()
                if not advapi32.GetAce(p_dacl, i, ctypes.byref(p_ace)):
                    raise BackupFileError("Destination parent directory ACE access error")

                ace_type = ctypes.cast(p_ace, ctypes.POINTER(ctypes.c_ubyte))[0]
                ace_flags = ctypes.cast(ctypes.c_void_p(p_ace.value + 1), ctypes.POINTER(ctypes.c_ubyte))[0]

                # Support standard allow (0) and deny (1); reject unsupported ACE types
                if ace_type not in (0, 1):
                    raise BackupFileError("Destination parent directory contains unsupported ACE type")

                p_mask = ctypes.cast(ctypes.c_void_p(p_ace.value + 4), ctypes.POINTER(wintypes.DWORD))[0]
                p_ace_sid = ctypes.c_void_p(p_ace.value + 8)
                p_sid_str = wintypes.LPWSTR()
                if not advapi32.ConvertSidToStringSidW(p_ace_sid, ctypes.byref(p_sid_str)):
                    raise BackupFileError("Destination parent directory ACE SID conversion error")
                ace_sid = p_sid_str.value
                kernel32.LocalFree(p_sid_str)

                if ace_type == 0:  # ACCESS_ALLOWED_ACE_TYPE
                    if ace_sid not in trusted_principals:
                        if p_mask & UNTRUSTED_WRITE_DELETE_MASK:
                            raise BackupFileError(
                                "Destination parent directory grants write/delete access to untrusted principals"
                            )
                    elif ace_sid in (expected_user_sid, "S-1-3-4"):
                        # Verify user has actual required creation rights on the directory (not inherit-only)
                        INHERIT_ONLY_ACE = 0x08
                        if not (ace_flags & INHERIT_ONLY_ACE):
                            FILE_ADD_FILE = 0x00000002
                            GENERIC_WRITE = 0x40000000
                            GENERIC_ALL = 0x10000000
                            FILE_ALL_ACCESS = 0x001F01FF
                            if (
                                (p_mask & FILE_ADD_FILE)
                                or (p_mask & GENERIC_WRITE)
                                or (p_mask & GENERIC_ALL)
                                or (p_mask & FILE_ALL_ACCESS == FILE_ALL_ACCESS)
                            ):
                                current_user_has_create_rights = True

                elif ace_type == 1:  # ACCESS_DENIED_ACE_TYPE
                    # If current user is explicitly denied write or add file, fail closed
                    if ace_sid in (expected_user_sid, "S-1-1-0"):
                        if (p_mask & 0x00000002) or (p_mask & 0x40000000) or (p_mask & 0x10000000):
                            raise BackupFileError("Destination parent directory denies write access to current user")

            if not current_user_has_create_rights:
                raise BackupFileError("Current user lacks required file creation rights on destination parent directory")

        finally:
            kernel32.LocalFree(p_sd)

    def get_windows_sddl_path(file_path: str) -> str:
        """Return the SDDL representation of a file's security descriptor."""
        SE_FILE_OBJECT = 1
        DACL_SECURITY_INFORMATION = 0x00000004
        OWNER_SECURITY_INFORMATION = 0x00000001
        p_owner = ctypes.c_void_p()
        p_group = ctypes.c_void_p()
        p_dacl = ctypes.c_void_p()
        p_sacl = ctypes.c_void_p()
        p_sd = ctypes.c_void_p()

        ret = advapi32.GetNamedSecurityInfoW(
            file_path,
            SE_FILE_OBJECT,
            DACL_SECURITY_INFORMATION | OWNER_SECURITY_INFORMATION,
            ctypes.byref(p_owner),
            ctypes.byref(p_group),
            ctypes.byref(p_dacl),
            ctypes.byref(p_sacl),
            ctypes.byref(p_sd),
        )
        if ret != 0:
            raise BackupFileError("GetNamedSecurityInfoW failed")
        try:
            p_out_sddl = wintypes.LPWSTR()
            SDDL_REVISION_1 = 1
            if not advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
                p_sd,
                SDDL_REVISION_1,
                DACL_SECURITY_INFORMATION | OWNER_SECURITY_INFORMATION,
                ctypes.byref(p_out_sddl),
                None,
            ):
                raise BackupFileError("ConvertSecurityDescriptorToStringSecurityDescriptorW failed")
            sddl = p_out_sddl.value
            kernel32.LocalFree(p_out_sddl)
            return sddl
        finally:
            kernel32.LocalFree(p_sd)


def _check_lexical_path_components(target_path: Union[str, Path]) -> None:
    """Walk original absolute lexical components with lstat before resolve, rejecting any symlink or junction.

    Lexical lstat errors other than ENOENT fail closed.
    """
    abs_str = os.path.abspath(str(target_path))
    abs_p = Path(abs_str)

    components = list(abs_p.parents)[::-1] + [abs_p]
    for comp in components:
        comp_str = str(comp)
        try:
            st = os.lstat(comp_str)
        except FileNotFoundError:
            continue
        except OSError as exc:
            if getattr(exc, "errno", None) == 2:  # ENOENT
                continue
            raise BackupFileError("Path component inspection failed") from None

        if stat.S_ISLNK(st.st_mode):
            raise BackupFileError("Path component contains symlink or reparse point")

        if (
            hasattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT")
            and getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise BackupFileError("Path component contains symlink or reparse point")

        if hasattr(os.path, "isjunction") and os.path.isjunction(comp_str):
            raise BackupFileError("Path component contains symlink or reparse point")


# --- Public API functions ---


def publish_backup(document: Dict[str, Any], destination: Union[str, Path]) -> Dict[str, Any]:
    """Atomically and securely publish a backup document to destination without replacement.

    Guarantees:
    - Codec schema validation and serialization before any filesystem I/O.
    - 16 MiB maximum document size bound.
    - Destination must not exist; existing files/directories are never overwritten.
    - Lexical path components inspected before resolve; symlinks/reparse points/junctions rejected.
    - Caller precondition: owner-controlled existing parent directory; no group/world-writable permissions.
    - Temp file created in same directory with private restricted DACL (Windows) or 0600 (POSIX).
    - Track created temp identity; collision never cleans someone else's file.
    - Data fully flushed and fsync'd before atomic publication via os.link (NO REPLACE).
    - If publication fails, destination remains byte-for-byte intact and only our temp is cleaned.
    - If post-publication uncertainty occurs, destination is preserved and uncertain failure raised.
    - Sanitized error messages from None; no data/key/path/SID leakage.
    """
    if not isinstance(document, dict):
        raise BackupFileError("document must be a dict")

    if not isinstance(destination, (str, Path)) or not str(destination).strip():
        raise BackupFileError("destination must be a non-empty str or Path")

    # 1. In-memory validation & serialization before any filesystem I/O
    try:
        _validate_supported_document(document)
        canonical_bytes = serialize_document(document)
    except BackupValidationError:
        raise BackupFileError("Backup document validation failed: schema or format error") from None
    except Exception:
        raise BackupFileError("Backup document serialization failed") from None

    size_bytes = len(canonical_bytes)
    if size_bytes > MAX_DOCUMENT_BYTES:
        raise BackupFileError("Backup document exceeds 16 MiB bound")

    # 2. Destination path lexical and parent security checks
    _check_lexical_path_components(destination)

    dest_path = Path(os.path.abspath(str(destination)))
    parent_dir = dest_path.parent

    if not parent_dir.exists():
        raise BackupFileError("Destination parent directory does not exist")
    if not parent_dir.is_dir():
        raise BackupFileError("Destination parent is not a directory")

    # Precondition: owner-controlled parent directory checks (without modifying ACLs)
    if sys.platform == "win32":
        user_sid = get_current_user_sid()
        verify_windows_parent_directory(str(parent_dir), user_sid)
    else:
        try:
            parent_st = os.lstat(str(parent_dir))
            if parent_st.st_uid != os.getuid():
                raise BackupFileError("Destination parent directory is not owned by current user")
            # Reject group-writable or world-writable parent
            if parent_st.st_mode & 0o022 != 0:
                raise BackupFileError("Destination parent directory is group or world writable")
        except BackupFileError:
            raise
        except Exception:
            raise BackupFileError("Failed to inspect destination parent directory") from None

    if dest_path.exists():
        raise BackupFileError("Destination file already exists")

    # 3. Create private temp file in same directory with identity tracking
    temp_name = f".tmp_backup_{secrets.token_hex(16)}.tmp"
    temp_path = parent_dir / temp_name
    fd: Optional[int] = None
    h_file: Optional[Any] = None
    created_temp_identity: Optional[Tuple[int, int]] = None

    try:
        if sys.platform == "win32":
            import msvcrt

            sddl = f"D:P(A;;FA;;;{user_sid})(A;;FA;;;SY)"
            p_sd = ctypes.c_void_p()
            SDDL_REVISION_1 = 1
            if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                sddl, SDDL_REVISION_1, ctypes.byref(p_sd), None
            ):
                raise BackupFileError("Security descriptor creation failed")

            try:
                sa = _SECURITY_ATTRIBUTES()
                sa.nLength = ctypes.sizeof(_SECURITY_ATTRIBUTES)
                sa.lpSecurityDescriptor = p_sd.value
                sa.bInheritHandle = False

                GENERIC_READ = 0x80000000
                GENERIC_WRITE = 0x40000000
                DELETE = 0x00010000
                SYNCHRONIZE = 0x00100000
                CREATE_NEW = 1
                FILE_ATTRIBUTE_NORMAL = 0x80

                desired_access = GENERIC_READ | GENERIC_WRITE | DELETE | SYNCHRONIZE
                h_file = kernel32.CreateFileW(
                    str(temp_path),
                    desired_access,
                    0,  # exclusive access, no share
                    ctypes.byref(sa),
                    CREATE_NEW,
                    FILE_ATTRIBUTE_NORMAL,
                    None,
                )
                if h_file == wintypes.HANDLE(-1).value:
                    raise BackupFileError("Temporary file creation failed")

                # Verify restricted owner & DACL at creation using GetSecurityInfo readback
                verify_windows_dacl_handle(h_file, user_sid)

                # Convert to C runtime file descriptor (fd takes ownership of handle)
                fd = msvcrt.open_osfhandle(h_file, os.O_RDWR | os.O_BINARY)
                h_file = None

                temp_st = os.fstat(fd)
                created_temp_identity = (temp_st.st_dev, temp_st.st_ino)
            finally:
                kernel32.LocalFree(p_sd)
        else:
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            try:
                fd = os.open(str(temp_path), flags, 0o600)
            except OSError:
                raise BackupFileError("Temporary file creation failed") from None

            temp_st = os.fstat(fd)
            created_temp_identity = (temp_st.st_dev, temp_st.st_ino)
            if stat.S_IMODE(temp_st.st_mode) != 0o600:
                raise BackupFileError("POSIX mode mismatch on created temporary file")

        # 4. Write canonical bytes, flush and fsync
        total_written = 0
        while total_written < len(canonical_bytes):
            chunk = canonical_bytes[total_written : total_written + 65536]
            try:
                written = os.write(fd, chunk)
            except OSError:
                raise BackupFileError("Failed to write backup content") from None
            if written == 0:
                raise BackupFileError("Zero bytes written during backup publication")
            total_written += written

        try:
            os.fsync(fd)
            os.close(fd)
        except OSError:
            raise BackupFileError("Failed to flush or close backup file descriptor") from None
        fd = None

        # 5. Atomic publication via os.link (NO REPLACE under races)
        try:
            os.link(str(temp_path), str(dest_path))
        except FileExistsError:
            raise BackupFileError("Atomic link publication failed: destination already exists") from None
        except OSError:
            raise BackupFileError("Atomic link publication failed") from None

        # 6. Post-publication verification and cleanup
        # If any step fails post-publication, destination is preserved; report uncertain failure.
        post_publication_error: Optional[str] = None
        try:
            if sys.platform == "win32":
                verify_windows_dacl_path(str(dest_path), user_sid)
            else:
                dir_fd = os.open(str(parent_dir), os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
        except Exception:
            post_publication_error = "Post-publication verification or fsync failed; destination preserved"

        try:
            os.unlink(str(temp_path))
        except Exception:
            if post_publication_error is None:
                post_publication_error = "Post-publication temp cleanup failed; destination preserved"

        if post_publication_error is not None:
            raise BackupFileError(post_publication_error)

    except BackupFileError:
        # Failure cleanup: clean our verified created temp file only; preserve destination
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if h_file is not None and sys.platform == "win32":
            try:
                kernel32.CloseHandle(h_file)
            except Exception:
                pass
        if created_temp_identity is not None and temp_path.exists():
            try:
                cur_st = os.lstat(str(temp_path))
                if (cur_st.st_dev, cur_st.st_ino) == created_temp_identity:
                    os.unlink(str(temp_path))
            except OSError:
                pass
        raise
    except Exception:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if h_file is not None and sys.platform == "win32":
            try:
                kernel32.CloseHandle(h_file)
            except Exception:
                pass
        if created_temp_identity is not None and temp_path.exists():
            try:
                cur_st = os.lstat(str(temp_path))
                if (cur_st.st_dev, cur_st.st_ino) == created_temp_identity:
                    os.unlink(str(temp_path))
            except OSError:
                pass
        raise BackupFileError("Backup publication failed unexpectedly") from None

    return {
        "sha256": document["sha256"],
        "row_counts": dict(document["row_counts"]),
        "size_bytes": size_bytes,
    }


def load_backup(path: Union[str, Path]) -> Dict[str, Any]:
    """Securely read and validate a backup document, returning the FULL document dict.

    Guarantees:
    - Lexical path components inspected before resolve; symlinks/reparse points/junctions rejected.
    - Native nonfollow handle / O_NOFOLLOW used before reading.
    - Inspect file identity, regular file, size, owner, and private ACL/mode on the SAME handle BEFORE read.
    - Compares original pre-open lstat identity to open handle fstat identity.
    - Bounded file read (16 MiB maximum).
    - Strict UTF-8 and duplicate JSON key rejection without echoing key names or contents.
    - Full schema and SHA-256 digest verification via validate_document.
    - Returns full document dict (not decoded rows).
    - Sanitized fixed error messages from None; no data/key/path/SID leakage.
    """
    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise BackupFileError("path must be a non-empty str or Path")

    # 1. Lexical ancestor path checks
    _check_lexical_path_components(path)

    file_path = Path(os.path.abspath(str(path)))

    # Record pre-open lstat identity
    try:
        pre_st = os.lstat(str(file_path))
    except FileNotFoundError:
        raise BackupFileError("Backup file does not exist") from None
    except OSError:
        raise BackupFileError("Failed to access backup file") from None

    if stat.S_ISLNK(pre_st.st_mode):
        raise BackupFileError("Backup path is a symlink or reparse point")
    if (
        hasattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT")
        and getattr(pre_st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise BackupFileError("Backup path is a symlink or reparse point")
    if hasattr(os.path, "isjunction") and os.path.isjunction(str(file_path)):
        raise BackupFileError("Backup path is a symlink or reparse point")
    if not stat.S_ISREG(pre_st.st_mode):
        raise BackupFileError("Backup path is not a regular file")
    if pre_st.st_size > MAX_DOCUMENT_BYTES:
        raise BackupFileError("Backup file exceeds 16 MiB bound")

    pre_identity = (pre_st.st_dev, pre_st.st_ino)

    fd: Optional[int] = None
    h_file: Optional[Any] = None
    raw_bytes: bytes = b""

    # 2. Nonfollow handle opening & security verification on the SAME handle before read
    try:
        if sys.platform == "win32":
            import msvcrt

            GENERIC_READ = 0x80000000
            FILE_SHARE_READ = 0x00000001
            OPEN_EXISTING = 3
            FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000

            h_file = kernel32.CreateFileW(
                str(file_path),
                GENERIC_READ,
                FILE_SHARE_READ,
                None,
                OPEN_EXISTING,
                FILE_FLAG_OPEN_REPARSE_POINT,
                None,
            )
            if h_file == wintypes.HANDLE(-1).value:
                err = ctypes.get_last_error()
                ERROR_FILE_NOT_FOUND = 2
                if err == ERROR_FILE_NOT_FOUND:
                    raise BackupFileError("Backup file does not exist")
                raise BackupFileError("Failed to open backup file")

            try:
                # Inspect handle file attributes and size
                info = _BY_HANDLE_FILE_INFORMATION()
                if not kernel32.GetFileInformationByHandle(h_file, ctypes.byref(info)):
                    raise BackupFileError("Failed to inspect backup file handle")

                FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
                FILE_ATTRIBUTE_DIRECTORY = 0x0010
                if info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT:
                    raise BackupFileError("Backup path is a symlink or reparse point")
                if info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY:
                    raise BackupFileError("Backup path is a directory, not a regular file")

                if info.nFileSizeHigh != 0 or info.nFileSizeLow > MAX_DOCUMENT_BYTES:
                    raise BackupFileError("Backup file exceeds 16 MiB bound")

                # Verify owner and protected DACL on this exact handle
                user_sid = get_current_user_sid()
                verify_windows_dacl_handle(h_file, user_sid)

                # Convert to C runtime fd and read
                fd = msvcrt.open_osfhandle(h_file, os.O_RDONLY | os.O_BINARY)
                h_file = None

                # Verify opened fstat identity matches original pre-open lstat identity
                post_st = os.fstat(fd)
                if (post_st.st_dev, post_st.st_ino) != pre_identity:
                    raise BackupFileError("Backup file identity mismatch between pre-open and open handle")
                if post_st.st_size > MAX_DOCUMENT_BYTES:
                    raise BackupFileError("Backup file exceeds 16 MiB bound")

                raw_bytes = os.read(fd, MAX_DOCUMENT_BYTES + 1)
                os.close(fd)
                fd = None
            finally:
                if h_file is not None and h_file != wintypes.HANDLE(-1).value:
                    kernel32.CloseHandle(h_file)
        else:
            flags = os.O_RDONLY
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            try:
                fd = os.open(str(file_path), flags)
            except FileNotFoundError:
                raise BackupFileError("Backup file does not exist") from None
            except OSError:
                raise BackupFileError("Failed to open backup file") from None

            try:
                post_st = os.fstat(fd)
                if (post_st.st_dev, post_st.st_ino) != pre_identity:
                    raise BackupFileError("Backup file identity mismatch between pre-open and open handle")
                if not stat.S_ISREG(post_st.st_mode):
                    raise BackupFileError("Backup path is not a regular file")
                if stat.S_IMODE(post_st.st_mode) != 0o600:
                    raise BackupFileError("Backup file permissions are not owner-private (0600)")
                if post_st.st_uid != os.getuid():
                    raise BackupFileError("Backup file is not owned by current user")
                if post_st.st_size > MAX_DOCUMENT_BYTES:
                    raise BackupFileError("Backup file exceeds 16 MiB bound")

                raw_bytes = os.read(fd, MAX_DOCUMENT_BYTES + 1)
                os.close(fd)
                fd = None
            finally:
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

    except BackupFileError:
        raise
    except Exception:
        raise BackupFileError("Failed to read backup file") from None

    if len(raw_bytes) > MAX_DOCUMENT_BYTES:
        raise BackupFileError("Backup file content exceeds 16 MiB bound")

    # 3. Parse UTF-8 text and validate JSON
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raise BackupFileError("Backup file is not valid UTF-8") from None

    def _object_pairs_hook(pairs: List[tuple]) -> Dict[str, Any]:
        seen: Set[str] = set()
        for k, _ in pairs:
            if k in seen:
                # Fixed sanitized error: do NOT echo key name
                raise BackupFileError("Backup file contains duplicate JSON keys")
            seen.add(k)
        return dict(pairs)

    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_object_pairs_hook,
            parse_constant=lambda c: (_ for _ in ()).throw(ValueError("Non-finite number in JSON")),
        )
    except BackupFileError:
        raise
    except Exception:
        raise BackupFileError("Backup file is not valid JSON") from None

    if not isinstance(parsed, dict):
        raise BackupFileError("Backup document must be a JSON object")

    # 4. Codec and digest validation
    try:
        _validate_supported_document(parsed)
    except BackupValidationError:
        raise BackupFileError("Backup document validation failed: schema mismatch or corrupt digest") from None
    except Exception:
        raise BackupFileError("Backup document validation failed") from None

    return parsed
