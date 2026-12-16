/* SPDX-License-Identifier: Apache-2.0 */
/*
 * credhelper.dll: the installer's door to Windows Credential Manager (rule 15).
 *
 * The installer's "Plaid API keys" page calls CredhelperWrite through Inno Setup's
 * external-function support, so the keys go from the masked fields straight into
 * Credential Manager: never a file, the registry, a command line or the install log.
 * The uninstaller calls CredhelperDeletePrefix when the user ticks "delete my Plaid
 * keys and bank connection tokens".
 *
 * Format, shared with the app's Credential Manager store (secrets/wincred.py, lane B):
 *   Type        CRED_TYPE_GENERIC
 *   Persist     CRED_PERSIST_LOCAL_MACHINE
 *   TargetName  "<app-id>/client-id", "<app-id>/secret/<environment>", ... exactly
 *               as branding.Identity derives them; the installer passes them in, so
 *               this file names no app (rule 25).
 *   Blob        the value as UTF-16-LE without a terminator (wcslen(value) * 2
 *               bytes), at most CRED_MAX_CREDENTIAL_BLOB_SIZE (2560) bytes.
 *
 * Every function returns a Win32 error code: ERROR_SUCCESS, ERROR_NOT_FOUND, or the
 * error Credential Manager gave. Nothing is logged or printed; no value is copied.
 * Exports are named in credhelper.def, so 32-bit builds export undecorated names.
 */

#define WIN32_LEAN_AND_MEAN
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <wincred.h>

#define MAX_VALUE_CHARS (CRED_MAX_CREDENTIAL_BLOB_SIZE / sizeof(WCHAR))
#define MAX_TARGET_CHARS 256 /* ample for "<app-id>/item/<item_id>" */

/* A target is "<namespace>/<rest>": non-empty on both sides of the first '/', no
 * wildcard, no control characters, and not too long. */
static BOOL valid_target(LPCWSTR target)
{
    size_t len, i;
    LPCWSTR slash;
    if (target == NULL) {
        return FALSE;
    }
    len = wcsnlen(target, MAX_TARGET_CHARS + 1);
    if (len < 3 || len > MAX_TARGET_CHARS) {
        return FALSE;
    }
    for (i = 0; i < len; i++) {
        if (target[i] < 0x20 || target[i] == L'*') {
            return FALSE;
        }
    }
    slash = wcschr(target, L'/');
    return slash != NULL && slash != target && slash[1] != L'\0';
}

/* A prefix is "<namespace>/": at least one character, then exactly one final '/'. */
static BOOL valid_prefix(LPCWSTR prefix, size_t *out_len)
{
    size_t len, i;
    if (prefix == NULL) {
        return FALSE;
    }
    len = wcsnlen(prefix, MAX_TARGET_CHARS + 1);
    if (len < 2 || len >= MAX_TARGET_CHARS || prefix[len - 1] != L'/') {
        return FALSE;
    }
    for (i = 0; i + 1 < len; i++) {
        if (prefix[i] < 0x20 || prefix[i] == L'*' || prefix[i] == L'/') {
            return FALSE;
        }
    }
    *out_len = len;
    return TRUE;
}

DWORD WINAPI CredhelperWrite(LPCWSTR target, LPCWSTR value)
{
    CREDENTIALW cred;
    size_t chars;
    if (!valid_target(target) || value == NULL) {
        return ERROR_INVALID_PARAMETER;
    }
    chars = wcsnlen(value, MAX_VALUE_CHARS + 1);
    if (chars == 0 || chars > MAX_VALUE_CHARS) {
        return ERROR_INVALID_PARAMETER;
    }
    ZeroMemory(&cred, sizeof(cred));
    cred.Type = CRED_TYPE_GENERIC;
    cred.TargetName = (LPWSTR)target;
    cred.CredentialBlobSize = (DWORD)(chars * sizeof(WCHAR));
    cred.CredentialBlob = (LPBYTE)value;
    cred.Persist = CRED_PERSIST_LOCAL_MACHINE;
    if (!CredWriteW(&cred, 0)) {
        return GetLastError();
    }
    return ERROR_SUCCESS;
}

/* ERROR_SUCCESS if the credential exists, ERROR_NOT_FOUND if not. The value is wiped
 * from the returned buffer before it is freed and never leaves this function. */
DWORD WINAPI CredhelperExists(LPCWSTR target)
{
    PCREDENTIALW found = NULL;
    if (!valid_target(target)) {
        return ERROR_INVALID_PARAMETER;
    }
    if (!CredReadW(target, CRED_TYPE_GENERIC, 0, &found)) {
        return GetLastError();
    }
    if (found->CredentialBlob != NULL && found->CredentialBlobSize > 0) {
        SecureZeroMemory(found->CredentialBlob, found->CredentialBlobSize);
    }
    CredFree(found);
    return ERROR_SUCCESS;
}

DWORD WINAPI CredhelperDelete(LPCWSTR target)
{
    if (!valid_target(target)) {
        return ERROR_INVALID_PARAMETER;
    }
    if (!CredDeleteW(target, CRED_TYPE_GENERIC, 0)) {
        return GetLastError();
    }
    return ERROR_SUCCESS;
}

/* Deletes every generic credential whose target starts with prefix ("<app-id>/").
 * Used only by the uninstaller, as a best effort: the app itself never lists
 * Credential Manager. *deleted receives the count (may be NULL). */
DWORD WINAPI CredhelperDeletePrefix(LPCWSTR prefix, DWORD *deleted)
{
    WCHAR filter[MAX_TARGET_CHARS + 2];
    size_t len;
    DWORD count = 0, i, removed = 0, result = ERROR_SUCCESS;
    PCREDENTIALW *creds = NULL;

    if (deleted != NULL) {
        *deleted = 0;
    }
    if (!valid_prefix(prefix, &len)) {
        return ERROR_INVALID_PARAMETER;
    }
    CopyMemory(filter, prefix, len * sizeof(WCHAR));
    filter[len] = L'*';
    filter[len + 1] = L'\0';
    if (!CredEnumerateW(filter, 0, &count, &creds)) {
        DWORD err = GetLastError();
        return err == ERROR_NOT_FOUND ? ERROR_SUCCESS : err;
    }
    for (i = 0; i < count; i++) {
        PCREDENTIALW c = creds[i];
        if (c->Type != CRED_TYPE_GENERIC || c->TargetName == NULL ||
            wcsncmp(c->TargetName, prefix, len) != 0) {
            continue;
        }
        if (c->CredentialBlob != NULL && c->CredentialBlobSize > 0) {
            SecureZeroMemory(c->CredentialBlob, c->CredentialBlobSize);
        }
        if (CredDeleteW(c->TargetName, CRED_TYPE_GENERIC, 0)) {
            removed++;
        } else {
            DWORD err = GetLastError();
            if (err != ERROR_NOT_FOUND) {
                result = err;
            }
        }
    }
    CredFree(creds);
    if (deleted != NULL) {
        *deleted = removed;
    }
    return result;
}
