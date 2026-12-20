"""Per-user Windows Credential Manager storage for Zuruf's OpenAI key."""
import re
import pywintypes
import win32cred

TARGET="Zuruf/OpenAI"
TYPE=win32cred.CRED_TYPE_GENERIC


def validate(value):
    if not isinstance(value,str):
        raise ValueError("Invalid OpenAI API key")
    value=value.strip()
    if not re.fullmatch(r"sk-[A-Za-z0-9_-]{20,1024}",value):
        raise ValueError("Invalid OpenAI API key")
    return value


def read(*,target=TARGET):
    try:
        data=win32cred.CredRead(target,TYPE,0)
    except pywintypes.error as exc:
        if exc.winerror==1168:  # ERROR_NOT_FOUND
            return None
        raise RuntimeError("Windows-Schlüsselspeicher ist nicht erreichbar.") from None
    try:
        blob=data["CredentialBlob"]
        value=blob if isinstance(blob,str) else blob.decode("utf-16-le")
        return validate(value)
    except (AttributeError,KeyError,UnicodeError,ValueError):
        raise RuntimeError("Der gespeicherte OpenAI-Key ist nicht lesbar.") from None


def write(value,*,target=TARGET):
    token=validate(value)
    try:
        win32cred.CredWrite({"Type":TYPE,"TargetName":target,
                            "CredentialBlob":token,
                            "Persist":win32cred.CRED_PERSIST_LOCAL_MACHINE},0)
    except pywintypes.error:
        raise RuntimeError("Windows konnte den OpenAI-Key nicht speichern.") from None
    if read(target=target)!=token:
        raise RuntimeError("Windows konnte den gespeicherten Key nicht bestätigen.")
    return token
